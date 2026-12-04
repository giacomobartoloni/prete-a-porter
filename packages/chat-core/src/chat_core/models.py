"""Shared message and preference models."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class ChatMessage(BaseModel):
    """A single conversation message.

    ``content`` accepts either a plain string or a list of content blocks,
    because OpenWebUI may send multimodal payloads.
    """

    model_config = ConfigDict(extra="ignore")

    role: str
    content: str | list[dict[str, Any]]


class ChatPreferences(BaseModel):
    """Conversation-level preferences an adapter can pin for its shell.

    Typed on purpose, and deliberately narrow: the values mirror the homily
    agent's ``UserPreferences`` literals, and the core never parses UI strings
    or button labels. An adapter that has no controls simply passes ``None``.
    """

    target_audience: Literal["adults", "youth", "children", "mixed"] | None = None
    tone: Literal["formal", "conversational", "poetic", "consolatory", "celebratory"] | None = None
    length: Literal["short", "medium", "long"] | None = None
