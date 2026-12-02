"""Structured direct-message helpers for A2A 1.0, not a transport wrapper."""

from typing import Any
from uuid import uuid4

from a2a.client import Client
from a2a.types import ContentTypeNotSupportedError, Message, Part, Role, SendMessageRequest
from google.protobuf.json_format import MessageToDict, ParseDict
from google.protobuf.struct_pb2 import Value


class InvalidAgentResult(ValueError):
    """The remote reply violates the direct structured-result contract."""


JSON_MEDIA_TYPE = "application/json"


def require_json_message(message: Message) -> None:
    """Reject message parts the agents do not advertise as supported input."""
    for part in message.parts:
        if part.media_type and part.media_type.lower() != JSON_MEDIA_TYPE:
            raise ContentTypeNotSupportedError()


def structured_message(payload: dict[str, Any], *, role: Role.ValueType, context_id: str = "") -> Message:
    """Encode an application object as a native protobuf Value."""
    return Message(
        message_id=uuid4().hex,
        role=role,
        context_id=context_id,
        parts=[Part(data=ParseDict(payload, Value()), media_type=JSON_MEDIA_TYPE)],
    )


def read_object(message: Message) -> dict[str, Any]:
    """Accept exactly one structured object; domain validation belongs to callers."""
    if len(message.parts) != 1 or not message.parts[0].HasField("data"):
        raise InvalidAgentResult("Expected one structured data part")
    part = message.parts[0]
    if part.media_type and part.media_type.lower() != JSON_MEDIA_TYPE:
        raise InvalidAgentResult("Unsupported structured media type")
    payload = MessageToDict(part.data)
    if not isinstance(payload, dict):
        raise InvalidAgentResult("Expected a JSON object")
    return payload


async def send_direct(client: Client, payload: dict[str, Any]) -> dict[str, Any]:
    """Return one typed domain outcome; never treat a task as a successful reply.

    SDK transport/protocol failures propagate. Domain errors retain their status
    for the existing tool-level error handling; no automatic retry is added.
    """
    request = SendMessageRequest(message=structured_message(payload, role=Role.ROLE_USER))
    result = None
    async for response in client.send_message(request):
        if result is not None or not response.HasField("message"):
            raise InvalidAgentResult("Expected exactly one direct message")
        message = response.message
        if message.role != Role.ROLE_AGENT or message.task_id:
            raise InvalidAgentResult("Expected an agent message without task ID")
        result = read_object(message)
        if result.get("status") not in ("success", "error"):
            raise InvalidAgentResult("Missing or unsupported domain status")
    if result is None:
        raise InvalidAgentResult("Agent returned no message")
    return result
