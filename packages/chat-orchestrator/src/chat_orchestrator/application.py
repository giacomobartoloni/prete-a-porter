"""Transport-independent chat execution shared by every adapter.

Two adapters run the same ReAct graph: the OpenAI-compatible HTTP surface
(``api/v1.py``) and the native Chainlit UI (``packages/prete-chat``). Message
conversion, reply extraction, the visible-token filter, the recursion limit and
the per-request timeout live here so the two cannot drift.

No FastAPI and no Chainlit imports: this module knows only LangGraph, LangChain
and sibling core modules. ``ChatMessage`` stays the OpenAI-shaped Pydantic model
because that is what every adapter already builds.
"""

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any, Literal

from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel

from .api.schemas import ChatMessage
from .config import get_chat_timeout_seconds
from .graph import get_graph
from .readings_presentation import RENDER_NODE

NO_RESPONSE: str = "No response"
RECURSION_LIMIT: int = 15
AGENT_NODE: str = "agent"


class ChatPreferences(BaseModel):
    """Conversation-level preferences an adapter can pin for its shell.

    Typed on purpose, and deliberately narrow: the values mirror the homily
    agent's ``UserPreferences`` literals, and the core never parses UI strings
    or button labels. An adapter that has no controls simply passes ``None``.
    """

    target_audience: Literal["adults", "youth", "children", "mixed"] | None = None
    tone: Literal["formal", "conversational", "poetic", "consolatory", "celebratory"] | None = None
    length: Literal["short", "medium", "long"] | None = None


PREFERENCE_BLOCK_TEMPLATE = (
    "Preferenze richieste dall'utente per questa conversazione: {pairs}. "
    "Usali salvo modifiche esplicite nella richiesta corrente. In refine_homily passa le modifiche "
    "esplicite delle preferenze in preference_changes; una semplice riscrittura le conserva."
)


def preference_block(preferences: ChatPreferences) -> str | None:
    """Deterministic one-line preference block, or ``None`` when nothing is set.

    ``exclude_none`` plus the model's field order keep the line stable, so the
    same preferences always produce the same prompt text.
    """
    provided = preferences.model_dump(exclude_none=True)
    if not provided:
        return None
    pairs = ", ".join(f"{key}={value}" for key, value in provided.items())
    return PREFERENCE_BLOCK_TEMPLATE.format(pairs=pairs)


def flatten_content(content: str | list[dict[str, Any]]) -> str:
    """Reduce a message content value to plain text.

    A list of content blocks is joined on the blocks whose ``type`` is
    ``"text"``; every other block kind is skipped.
    """
    if isinstance(content, str):
        return content
    return "\n".join(
        block.get("text", "") for block in content if isinstance(block, dict) and block.get("type") == "text"
    )


def to_langchain_messages(
    messages: list[ChatMessage],
    preferences: ChatPreferences | None = None,
) -> list[BaseMessage]:
    """Map OpenAI roles onto LangChain messages.

    Unknown roles become HumanMessage. When ``preferences`` are provided, a
    system message carrying the deterministic block is prepended; it exists
    only for this invocation and is never persisted by any adapter.
    """
    converted: list[BaseMessage] = []
    for message in messages:
        text = flatten_content(message.content)
        if message.role == "assistant":
            converted.append(AIMessage(content=text))
        elif message.role == "system":
            converted.append(SystemMessage(content=text))
        else:
            converted.append(HumanMessage(content=text))
    if preferences is not None:
        block = preference_block(preferences)
        if block is not None:
            converted.insert(0, SystemMessage(content=block))
    return converted


def websocket_history_to_messages(
    history: list[dict[str, Any]] | None,
    text: str,
) -> list[ChatMessage]:
    """Build ChatMessages for the legacy WebSocket loop.

    Only ``user`` and ``assistant`` roles are accepted. Missing role defaults
    to ``user``. Client-supplied ``system`` (or any other) role is coerced to
    ``user`` so history cannot inject system authority.
    """
    messages: list[ChatMessage] = []
    for entry in history or []:
        content = entry.get("content")
        if not content:
            continue
        role = entry.get("role") or "user"
        if role not in ("user", "assistant"):
            role = "user"
        messages.append(ChatMessage(role=role, content=content))
    messages.append(ChatMessage(role="user", content=text))
    return messages


def extract_reply_text(result: dict[str, Any]) -> str:
    """Pull the assistant's reply out of a graph invocation result."""
    messages = result.get("messages") or []
    ai_messages = [m for m in messages if isinstance(m, AIMessage)]
    if not ai_messages:
        return NO_RESPONSE

    raw = ai_messages[-1].content
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        joined = "\n".join(
            block.get("text", "") for block in raw if isinstance(block, dict) and block.get("type") == "text"
        )
        return joined or str(raw)
    return str(raw)


def is_visible_token(chunk: object, metadata: dict[str, Any] | None) -> bool:
    """Decide whether a streamed chunk belongs in the user-visible answer.

    The deterministic reading renderer emits a single complete AIMessage.
    For the ordinary agent path, two conditions apply:

    1. The ``agent`` node binds tools, so a tool-calling turn streams chunks
       with ``tool_call_chunks`` populated and empty content. Emitting those
       would leak raw tool-call JSON into the chat. Note the empty case is
       ``[]``, not ``None``, so the check is truthiness.
    2. Accepting only ``AIMessageChunk`` is defence-in-depth. LangGraph's
       built-in dedupe already suppresses the full ``AIMessage`` that
       ``on_llm_end`` re-emits, because it carries the same message id as the
       deltas. That dedupe relies on the provider returning a stable id, which
       is convention rather than contract, so the type filter removes the
       dependency at no cost.
    """
    if metadata and metadata.get("langgraph_node") == RENDER_NODE:
        # The deterministic terminal node emits one complete AIMessage, not deltas.
        return (isinstance(chunk, AIMessage) and not isinstance(chunk, AIMessageChunk)
                and isinstance(chunk.content, str) and bool(chunk.content) and not chunk.tool_calls)
    if not isinstance(chunk, AIMessageChunk):
        return False
    if not metadata or metadata.get("langgraph_node") != AGENT_NODE:
        return False
    if getattr(chunk, "tool_call_chunks", None):
        return False
    content = chunk.content
    return isinstance(content, str) and content != ""


async def run_chat(
    messages: list[ChatMessage],
    *,
    session_id: str | None = None,
    preferences: ChatPreferences | None = None,
) -> str:
    """Run the ReAct graph once and return the assistant's reply text.

    ``session_id`` is correlation metadata for the graph (an adapter passes its
    thread id); it creates no server-side conversation state. The whole
    invocation is bounded by ``CHAT_REQUEST_TIMEOUT_SECONDS``; a ``TimeoutError``
    propagates to the caller, which owns the user-facing mapping.
    """
    graph = await get_graph()
    state: dict[str, Any] = {"messages": to_langchain_messages(messages, preferences)}
    if session_id is not None:
        state["session_id"] = session_id
    async with asyncio.timeout(get_chat_timeout_seconds()):
        result = await graph.ainvoke(state, config={"recursion_limit": RECURSION_LIMIT})
    return extract_reply_text(result)


async def stream_chat(
    messages: list[ChatMessage],
    *,
    session_id: str | None = None,
    config: Mapping[str, Any] | None = None,
    preferences: ChatPreferences | None = None,
    liturgical_context: dict[str, Any] | None = None,
    homily_context: dict[str, Any] | None = None,
    on_state_update: Callable[[dict[str, Any]], None] | None = None,
) -> AsyncIterator[tuple[object, dict[str, Any]]]:
    """Stream one graph run as native LangGraph ``(chunk, metadata)`` tuples.

    ``config`` is merged into the invocation config, which is how an adapter
    attaches its own callbacks (for example Chainlit's step-producing handler).
    Each adapter filters the tuples itself: ``is_visible_token`` selects answer
    text, callbacks select execution steps. The run is bounded by
    ``CHAT_REQUEST_TIMEOUT_SECONDS``; partial tokens already yielded stay valid.
    """
    graph = await get_graph()
    state: dict[str, Any] = {"messages": to_langchain_messages(messages, preferences)}
    if session_id is not None:
        state["session_id"] = session_id
    from .context import parse_liturgical_context

    context = parse_liturgical_context(liturgical_context)
    if context:
        state["liturgical_context"] = context
    draft = parse_liturgical_context(homily_context)
    if draft:
        state["homily_context"] = draft
    if preferences is not None:
        state["preference_overrides"] = preferences.model_dump(exclude_none=True)
    invocation_config = {"recursion_limit": RECURSION_LIMIT, **(config or {})}
    stream_mode = ["messages", "values"] if on_state_update else "messages"
    stream_options = {"stream_mode": stream_mode}
    if on_state_update:
        stream_options["version"] = "v2"
    async with asyncio.timeout(get_chat_timeout_seconds()):
        async for part in graph.astream(state, config=invocation_config, **stream_options):
            if on_state_update is None:
                yield part
            elif part["type"] == "values":
                on_state_update(part["data"])
            elif part["type"] == "messages":
                yield part["data"]
