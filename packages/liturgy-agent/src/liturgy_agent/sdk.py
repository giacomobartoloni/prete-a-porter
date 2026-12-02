"""A2A 1.0 boundary for the existing liturgy operations."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any, Literal

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.types import AgentSkill, InternalError, Role, UnsupportedOperationError
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from prete_agent_support.sdk_messages import (
    InvalidAgentResult, read_object, require_json_message, structured_message,
)
from prete_agent_support.sdk_server import create_sdk_app

logger = logging.getLogger(__name__)


class LiturgyRequestError(ValueError):
    """An expected domain rejection, not an unexpected service failure."""


Ritual = Literal["marriage", "baptism", "funeral"]
Occasion = Literal["sunday", "mass", "weekday", "daily", "marriage", "baptism", "funeral"]


class ReadingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation: Literal["get_readings"]
    occasion: Occasion
    date: str | None = None

    @field_validator("date")
    @classmethod
    def validate_date(cls, value: str | None) -> str | None:
        if value is not None and date.fromisoformat(value).isoformat() != value:
            raise ValueError("Expected YYYY-MM-DD")
        return value


class LectionaryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation: Literal["get_lectionary"]
    occasion: Ritual


class LiturgyExecutor(AgentExecutor):
    def __init__(
        self, handler: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
        *, timeout: float = 55.0,
    ) -> None:
        self._handler = handler
        self._timeout = timeout

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        try:
            if context.message is None or context.message.role != Role.ROLE_USER:
                raise InvalidAgentResult("Expected message")
            require_json_message(context.message)
            payload = read_object(context.message)
            request: ReadingsRequest | LectionaryRequest
            if payload.get("operation") == "get_readings":
                if isinstance(payload.get("occasion"), str):
                    payload["occasion"] = payload["occasion"].lower()
                request = ReadingsRequest.model_validate(payload)
            else:
                request = LectionaryRequest.model_validate(payload)
        except (InvalidAgentResult, ValidationError):
            result = {"status": "error", "error": "invalid_request"}
        else:
            try:
                async with asyncio.timeout(self._timeout):
                    result = await self._handler(
                        request.operation,
                        request.model_dump(exclude={"operation"}, exclude_none=True),
                    )
                if request.operation == "get_lectionary":
                    result = {"status": "success", **result}
            except TimeoutError:
                result = {"status": "error", "error": "deadline_exceeded"}
            except LiturgyRequestError:
                result = {"status": "error", "error": "invalid_request"}
            except Exception as exc:
                # The SDK includes exception text in RPC errors. Do not propagate
                # arbitrary upstream text or exception chains to the client/logs.
                logger.error("Unexpected liturgy failure (%s)", type(exc).__name__)
                raise InternalError("Internal error") from None

        try:
            message = structured_message(result, role=Role.ROLE_AGENT, context_id=context.context_id or "")
        except Exception as exc:
            logger.error("Could not encode liturgy result (%s)", type(exc).__name__)
            raise InternalError("Internal error") from None
        await event_queue.enqueue_event(message)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise UnsupportedOperationError("No direct-message task to cancel")


def create_liturgy_app(
    handler: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
    *, agent_url: str, timeout: float = 55.0,
) -> FastAPI:
    """Expose the two current liturgy skills over the official SDK."""
    return create_sdk_app(
        executor=LiturgyExecutor(handler, timeout=timeout),
        name="liturgy_agent", description="Retrieve Roman Rite readings and ritual lectionaries.",
        agent_url=agent_url,
        skills=[
            AgentSkill(id="get_readings", name="Get readings",
                       description="Structured get_readings operation with occasion and optional ISO date.",
                       tags=["liturgy", "readings"],
                       examples=['{"operation":"get_readings","occasion":"mass","date":"2026-05-19"}']),
            AgentSkill(id="get_lectionary", name="Get lectionary",
                       description="Structured get_lectionary operation for marriage, baptism or funeral.",
                       tags=["liturgy", "lectionary"],
                       examples=['{"operation":"get_lectionary","occasion":"marriage"}']),
        ],
    )
