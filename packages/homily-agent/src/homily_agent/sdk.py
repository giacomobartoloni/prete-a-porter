"""Official A2A boundary and request-owned deadline for Homily Agent."""

import asyncio
import logging
import math
import os
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any, Literal

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.types import AgentSkill, InternalError, Role, UnsupportedOperationError
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from prete_agent_support.references import ReferenceSelection
from prete_agent_support.sdk_messages import (
    InvalidAgentResult, read_object, require_json_message, structured_message,
)
from prete_agent_support.sdk_server import create_sdk_app
from homily_agent.errors import HomilyOutputLimitError, InvalidHomilyOutputError
from homily_agent.state import LiturgicalReading, UserPreferences

logger = logging.getLogger(__name__)

_VALIDATION_REASON_CODES = {
    "Value error, A complete existing draft is required": "existing_draft_required",
    "Value error, A generation request cannot include a draft": "draft_not_allowed_for_generation",
    "Value error, An explicit liturgical date is required": "liturgical_date_required",
    "Value error, Conflicting occasion": "occasion_conflict",
    "Value error, Invalid date": "invalid_date",
    "Value error, Conflicting date": "metadata_date_conflict",
    "Value error, Incomplete readings": "incomplete_required_readings",
    "Value error, Incomplete optional reading": "incomplete_optional_reading",
    "Value error, Unknown preferences": "unknown_preference_keys",
}


class HomilyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["generate", "refine", "adjust_tone"]
    occasion: Literal["mass", "marriage", "baptism", "funeral"] = "mass"
    liturgical_data: dict[str, Any]
    preferences: dict[str, Any] = Field(default_factory=dict)
    existing_draft: str | None = None
    references: ReferenceSelection | None = None

    @model_validator(mode="after")
    def validate_domain(self):
        if self.operation != "generate" and not (self.existing_draft and self.existing_draft.strip()):
            raise ValueError("A complete existing draft is required")
        if self.operation == "generate" and self.existing_draft is not None:
            raise ValueError("A generation request cannot include a draft")
        data = dict(self.liturgical_data)
        if not isinstance(data.get("date"), str):
            raise ValueError("An explicit liturgical date is required")
        data.setdefault("occasion", self.occasion)
        metadata = data.get("metadata")
        if isinstance(metadata, dict):
            data["metadata"] = {"occasion": self.occasion, **metadata}
        readings = LiturgicalReading.model_validate(data)
        if readings.occasion != self.occasion or (
            metadata is not None and readings.metadata.occasion != self.occasion
        ):
            raise ValueError("Conflicting occasion")
        if date.fromisoformat(readings.date).isoformat() != readings.date:
            raise ValueError("Invalid date")
        if metadata is not None and readings.metadata.date != readings.date:
            raise ValueError("Conflicting date")
        required = [readings.first_reading, readings.psalm, readings.gospel]
        if self.occasion == "mass" and (
            date.fromisoformat(readings.date).weekday() == 6
            or (metadata is not None and readings.metadata.sunday_or_weekday == "Sunday")
        ):
            required.append(readings.second_reading)
        if any(r is None or not r.reference.strip() or not r.text.strip() for r in required):
            raise ValueError("Incomplete readings")
        if any(r is not None and (not r.reference.strip() or not r.text.strip())
               for r in (readings.second_reading, readings.psalm)):
            raise ValueError("Incomplete optional reading")
        # A protobuf Value represents every JSON number as a double.
        for key in ("target_word_count", "max_word_count"):
            value = self.preferences.get(key)
            if type(value) is float and value.is_integer():
                self.preferences[key] = int(value)
        if set(self.preferences) - set(UserPreferences.model_fields):
            raise ValueError("Unknown preferences")
        UserPreferences.model_validate(self.preferences)
        if self.references:
            from homily_agent.rag.references import resolve_selection

            resolve_selection(self.references)
        return self


class HomilyExecutor(AgentExecutor):
    """Bound admitted work and cancel the async operation at the server deadline."""

    def __init__(
        self, handler: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
        *, timeout: float, max_concurrent: int = 4,
    ) -> None:
        if not math.isfinite(timeout) or timeout <= 0 or max_concurrent < 1:
            raise ValueError("Invalid Homily execution limits")
        self._handler = handler
        self._timeout = timeout
        self._max_concurrent = max_concurrent
        self._active: set[asyncio.Task] = set()

    def _finished(self, task: asyncio.Task) -> None:
        self._active.discard(task)
        if not task.cancelled():
            task.exception()  # Consume abandoned failures, never log payloads.

    async def _run(self, request: HomilyRequest) -> dict[str, Any]:
        if len(self._active) >= self._max_concurrent:
            return {"status": "error", "error": "agent_busy"}
        task = asyncio.create_task(self._handler(
            request.operation,
            request.model_dump(exclude={"operation"}, exclude_none=True),
        ))
        self._active.add(task)
        task.add_done_callback(self._finished)
        try:
            done, _ = await asyncio.wait({task}, timeout=self._timeout)
            if not done:
                task.cancel()
                return {"status": "error", "error": "deadline_exceeded"}
            return task.result()
        except asyncio.CancelledError:
            task.cancel()
            raise

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        try:
            if context.message is None or context.message.role != Role.ROLE_USER:
                raise InvalidAgentResult("Expected user message")
            require_json_message(context.message)
            request = HomilyRequest.model_validate(read_object(context.message))
        except ValidationError as exc:
            safe_errors = []
            for error in exc.errors(include_url=False, include_context=False, include_input=False):
                location = error["loc"]
                if "references" in location and "locator" in location:
                    location = (*location[:location.index("locator") + 1], "<coordinate>")
                if error["type"] == "extra_forbidden" and location:
                    location = (*location[:-1], "<unknown>")
                detail = {"loc": location, "type": error["type"]}
                reason_code = _VALIDATION_REASON_CODES.get(error.get("msg", ""))
                if reason_code:
                    detail["reason"] = reason_code
                elif not error["loc"] and error["type"] == "value_error":
                    detail["reason"] = "domain_validation"
                safe_errors.append(detail)
            logger.warning("Rejected homily request validation: %s", safe_errors)
            result = {"status": "error", "error": "invalid_request"}
        except InvalidAgentResult as exc:
            logger.warning("Rejected homily message structure (%s)", type(exc).__name__)
            result = {"status": "error", "error": "invalid_request"}
        else:
            try:
                result = await self._run(request)
            except HomilyOutputLimitError as exc:
                logger.warning("Homily provider stopped at its output token limit")
                result = {"status": "error", "error": "output_token_limit", "message": str(exc)}
            except InvalidHomilyOutputError:
                logger.warning("Homily model output did not satisfy hard constraints")
                result = {"status": "error", "error": "invalid_model_output"}
            except Exception as exc:
                logger.error("Unexpected homily failure (%s)", type(exc).__name__)
                raise InternalError("Internal error") from None
        try:
            message = structured_message(result, role=Role.ROLE_AGENT, context_id=context.context_id or "")
        except Exception as exc:
            logger.error("Could not encode homily result (%s)", type(exc).__name__)
            raise InternalError("Internal error") from None
        await event_queue.enqueue_event(message)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise UnsupportedOperationError("No direct-message task to cancel")

    async def aclose(self) -> None:
        """Drain already-cancelled work without releasing its slot early."""
        active = tuple(self._active)
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)


def create_homily_app(
    handler: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
    *, agent_url: str, timeout: float | None = None, max_concurrent: int = 4,
) -> FastAPI:
    budget = float(os.getenv("HOMILY_REQUEST_TIMEOUT_SECONDS", "110"))
    deadline = timeout if timeout is not None else budget - 5
    if not math.isfinite(budget) or not 0 < deadline < budget:
        raise ValueError("Homily server deadline must be below its client budget")
    executor = HomilyExecutor(handler, timeout=deadline, max_concurrent=max_concurrent)
    return create_sdk_app(
        executor=executor, name="homily_agent",
        description="Generate or revise complete homilies from supplied liturgical data.",
        agent_url=agent_url,
        skills=[
            AgentSkill(id=operation, name=title, description=description, tags=["homily"])
            for operation, title, description in (
                ("generate", "Generate homily", "Generate from complete liturgical readings."),
                ("refine", "Refine homily", "Rewrite the supplied complete draft."),
                ("adjust_tone", "Adjust tone", "Rewrite the supplied draft with updated tone."),
            )
        ],
        on_close=executor.aclose,
    )
