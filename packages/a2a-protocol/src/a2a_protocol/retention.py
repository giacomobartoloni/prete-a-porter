"""Bounded terminal-task retention for the official A2A SDK.

The SDK owns task storage, copying, filtering and pagination. This policy
owns only expiration and a process-wide terminal snapshot budget.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic

from a2a.server.context import ServerCallContext
from a2a.server.owner_resolver import OwnerResolver, resolve_user_scope
from a2a.server.tasks import InMemoryTaskStore, TaskStore
from a2a.types import ListTasksRequest, ListTasksResponse, Task, TaskState

# INPUT_REQUIRED and AUTH_REQUIRED are resumable, not eviction candidates.
_FINAL = frozenset({
    TaskState.TASK_STATE_COMPLETED,
    TaskState.TASK_STATE_FAILED,
    TaskState.TASK_STATE_CANCELED,
    TaskState.TASK_STATE_REJECTED,
})


@dataclass(frozen=True)
class _Retained:
    expires_at: float
    size: int


class BoundedTaskStore(TaskStore):
    """Apply lazy TTL and hard count/serialized-byte caps to final snapshots.

    Active and interrupted tasks are never evicted by this policy. An oversized
    final snapshot expires immediately; it is not truncated. The response itself
    remains the SDK's responsibility. The budget is not an RSS or ingress limit.
    Use one store per single-process agent, not across workers.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float = 600,
        max_tasks: int = 128,
        max_bytes: int = 8 * 1024 * 1024,
        clock: Callable[[], float] = monotonic,
        owner_resolver: OwnerResolver = resolve_user_scope,
    ) -> None:
        if not (0 < ttl_seconds < float("inf")) or max_tasks < 1 or max_bytes < 1:
            raise ValueError("Retention limits must be positive and finite")
        self._ttl = ttl_seconds
        self._max_tasks = max_tasks
        self._max_bytes = max_bytes
        self._clock = clock
        self._owner_resolver = owner_resolver
        # Freeze the resolved owner rather than retaining request contexts or
        # credentials. The delegate still scopes every operation by owner.
        self._store = InMemoryTaskStore(owner_resolver=lambda context: context.tenant)
        self._terminal: dict[tuple[str, str], _Retained] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def _scope(owner: str) -> ServerCallContext:
        return ServerCallContext(tenant=owner)

    async def _evict(self, key: tuple[str, str]) -> None:
        owner, task_id = key
        await self._store.delete(task_id, self._scope(owner))
        self._terminal.pop(key, None)

    async def _expire(self, now: float) -> None:
        for key, entry in tuple(self._terminal.items()):
            if entry.expires_at <= now:
                await self._evict(key)

    async def _trim(self) -> None:
        while (
            len(self._terminal) > self._max_tasks
            or sum(entry.size for entry in self._terminal.values()) > self._max_bytes
        ):
            await self._evict(next(iter(self._terminal)))

    async def save(self, task: Task, context: ServerCallContext) -> None:
        owner = self._owner_resolver(context)
        key = (owner, task.id)
        async with self._lock:
            now = self._clock()
            await self._expire(now)
            await self._store.save(task, self._scope(owner))
            self._terminal.pop(key, None)
            if task.status.state in _FINAL:
                size = task.ByteSize()
                if size > self._max_bytes:
                    await self._evict(key)
                else:
                    self._terminal[key] = _Retained(now + self._ttl, size)
                    await self._trim()

    async def get(self, task_id: str, context: ServerCallContext) -> Task | None:
        owner = self._owner_resolver(context)
        async with self._lock:
            await self._expire(self._clock())
            return await self._store.get(task_id, self._scope(owner))

    async def list(self, params: ListTasksRequest, context: ServerCallContext) -> ListTasksResponse:
        owner = self._owner_resolver(context)
        async with self._lock:
            await self._expire(self._clock())
            return await self._store.list(params, self._scope(owner))

    async def delete(self, task_id: str, context: ServerCallContext) -> None:
        owner = self._owner_resolver(context)
        async with self._lock:
            await self._expire(self._clock())
            await self._store.delete(task_id, self._scope(owner))
            self._terminal.pop((owner, task_id), None)
