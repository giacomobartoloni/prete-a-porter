"""Retention policy tests against the pinned SDK's real in-memory store."""

import asyncio

import pytest
from a2a.auth.user import User
from a2a.server.context import ServerCallContext
from a2a.types import ListTasksRequest, Task, TaskState, TaskStatus

from prete_agent_support.retention import BoundedTaskStore


def task(task_id, state=TaskState.TASK_STATE_FAILED, *, context_id="ctx"):
    return Task(id=task_id, context_id=context_id, status=TaskStatus(state=state))


class NamedUser(User):
    def __init__(self, name: str) -> None:
        self._name = name

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def user_name(self) -> str:
        return self._name


def store(**kwargs):
    return BoundedTaskStore(**kwargs)


@pytest.mark.asyncio
async def test_global_cap_is_owner_scoped_and_preserves_resumable_tasks():
    s = store(max_tasks=2)
    a = ServerCallContext(user=NamedUser("a"))
    b = ServerCallContext(user=NamedUser("b"))
    await s.save(task("active", TaskState.TASK_STATE_WORKING), a)
    await s.save(task("input", TaskState.TASK_STATE_INPUT_REQUIRED), a)
    await s.save(task("same"), a)
    await s.save(task("same"), b)
    await s.save(task("new"), b)
    assert await s.get("same", a) is None
    assert await s.get("same", b) is not None
    assert await s.get("active", a) is not None
    assert await s.get("input", a) is not None
    assert await s.get("new", a) is None
    assert {t.id for t in (await s.list(ListTasksRequest(), b)).tasks} == {"same", "new"}


@pytest.mark.asyncio
async def test_ttl_replacement_delete_and_copy_semantics():
    now = [0.0]
    s = store(ttl_seconds=10, clock=lambda: now[0], max_tasks=2)
    ctx = ServerCallContext(tenant="a")
    original = task("one")
    await s.save(original, ctx)
    original.context_id = "mutated"
    got = await s.get("one", ctx)
    assert got.context_id == "ctx"
    got.context_id = "mutated again"
    assert (await s.get("one", ctx)).context_id == "ctx"
    now[0] = 9
    await s.save(task("one"), ctx)
    await s.save(task("two"), ctx)
    now[0] = 10
    assert await s.get("one", ctx) is not None
    await s.delete("two", ctx)
    await s.save(task("three"), ctx)
    now[0] = 19
    assert await s.get("one", ctx) is None
    assert await s.get("three", ctx) is not None
    now[0] = 20
    assert await s.get("three", ctx) is None


@pytest.mark.asyncio
async def test_byte_budget_and_oversized_snapshot():
    ctx = ServerCallContext()
    first, second = task("one"), task("two")
    s = store(max_bytes=first.ByteSize() + second.ByteSize() - 1)
    await s.save(first, ctx)
    await s.save(second, ctx)
    assert await s.get("one", ctx) is None
    assert await s.get("two", ctx) is not None
    await s.save(task("oversized", context_id="x" * 1000), ctx)
    assert await s.get("oversized", ctx) is None
    assert await s.get("two", ctx) is not None


@pytest.mark.asyncio
async def test_nonterminal_replacement_is_not_evicted():
    now = [0.0]
    s = store(ttl_seconds=1, max_tasks=1, clock=lambda: now[0])
    ctx = ServerCallContext()
    await s.save(task("one"), ctx)
    await s.save(task("one", TaskState.TASK_STATE_WORKING), ctx)
    await s.save(task("two"), ctx)
    now[0] = 10
    assert await s.get("one", ctx) is not None
    assert await s.get("two", ctx) is None


@pytest.mark.asyncio
async def test_concurrent_saves_and_sdk_pagination():
    s = store(max_tasks=5)
    ctx = ServerCallContext()
    await asyncio.gather(*(s.save(task(str(i)), ctx) for i in range(30)))
    seen = set()
    token = ""
    while True:
        page = await s.list(ListTasksRequest(page_size=2, page_token=token), ctx)
        seen.update(t.id for t in page.tasks)
        token = page.next_page_token
        if not token:
            break
    assert len(seen) == 5
    await asyncio.gather(*(s.delete(task_id, ctx) for task_id in seen))
    assert not (await s.list(ListTasksRequest(), ctx)).tasks


@pytest.mark.parametrize("kwargs", [{"ttl_seconds": 0}, {"ttl_seconds": float("inf")}, {"max_tasks": 0}, {"max_bytes": 0}])
def test_reject_invalid_limits(kwargs):
    with pytest.raises(ValueError):
        BoundedTaskStore(**kwargs)
