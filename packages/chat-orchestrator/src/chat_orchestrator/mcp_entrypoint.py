"""Opt-in local MCP transport over the existing chat application boundary."""

import asyncio
import logging
import secrets
from typing import Annotated, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from chat_core.application import NO_RESPONSE, run_chat
from chat_core.models import ChatMessage, ChatPreferences
from chat_core.rate_limiter import get_rate_limiter

logger = logging.getLogger(__name__)
MAX_HISTORY_CHARACTERS = 64_000
LOCAL_HOSTS = frozenset({"localhost:8000", "127.0.0.1:8000", "[::1]:8000"})
QUOTA_KEY = "mcp:local"


class HistoryMessage(BaseModel):
    """Only plain-text, unprivileged conversation roles are accepted."""

    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    content: Annotated[str, Field(strict=True, min_length=1, max_length=16_000)]


class Preferences(ChatPreferences):
    model_config = ConfigDict(extra="forbid")


class ReplyMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    content: str


class ChatReply(BaseModel):
    message: ReplyMessage


def validate_history(messages: list[HistoryMessage]) -> None:
    if messages[0].role != "user" or messages[-1].role != "user":
        raise ToolError("History must start and end with a user message.")
    if any(not item.content.strip() for item in messages):
        raise ToolError("Messages must not be blank.")
    if any(a.role == b.role for a, b in zip(messages, messages[1:])):
        raise ToolError("History must alternate user and assistant messages.")
    if sum(len(item.content) for item in messages) > MAX_HISTORY_CHARACTERS:
        raise ToolError("Conversation history is too large.")


def create_server() -> MCPServer:
    """Register one stateless conversation tool; do not expose specialist tools."""
    server = MCPServer(
        "prete-a-porter",
        instructions=(
            "Delegate liturgical and homily preparation requests to this tool. "
            "Supply the relevant full conversation, including earlier drafts and clarifications. "
            "Preserve the returned text and citations; do not invent sources. "
            "Homilies are experimental drafts for pastoral review."
        ),
        subscriptions=False,
    )
    slots = asyncio.Semaphore(2)

    @server.tool(structured_output=True)
    async def chat(
        messages: Annotated[list[HistoryMessage], Field(min_length=1, max_length=40)],
        ctx: Context,
        preferences: Preferences | None = None,
    ) -> ChatReply:
        """Run Prête-à-Porter's conversational supervisor for one turn.

        Pass the conversation in chronological order, ending in the current user
        request. The server stores no conversation history. The result is a draft
        or follow-up question, not authoritative pastoral advice.
        """
        validate_history(messages)
        if slots.locked():
            raise ToolError("Il servizio è occupato. Riprova più tardi.")
        async with slots:
            try:
                limiter = await get_rate_limiter()
                quota = await limiter.check_and_increment(QUOTA_KEY)
                if not quota.ok:
                    raise ToolError("Hai raggiunto il limite di messaggi. Riprova più tardi.")
                await ctx.report_progress(0, 1, "Elaborazione della richiesta.")
                reply = await run_chat(
                    [ChatMessage(role=item.role, content=item.content) for item in messages],
                    preferences=preferences,
                )
                if not reply.strip() or reply == NO_RESPONSE:
                    raise ToolError("Non è stata generata una risposta.")
                await ctx.report_progress(1, 1, "Risposta completata.")
                return ChatReply(message=ReplyMessage(content=reply))
            except ToolError:
                raise
            except TimeoutError:
                raise ToolError("La richiesta ha superato il tempo massimo di elaborazione.") from None
            except Exception:
                # Do not echo provider exceptions, credentials or conversation text.
                logger.error("MCP chat execution failed")
                raise ToolError("Si è verificato un errore nel generare la risposta.") from None

    return server


class LocalMCPAuth:
    """Protect every MCP method, including discovery, independently of /v1."""

    def __init__(self, app: ASGIApp, key: str) -> None:
        self.app = app
        self.key = key.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)
        hosts = headers.getlist("host")
        origins = headers.getlist("origin")
        if (
            len(hosts) != 1
            or hosts[0] not in LOCAL_HOSTS
            or (origins and origins != [f"http://{hosts[0]}"])
        ):
            await JSONResponse({"error": "Invalid Host or Origin"}, status_code=403)(scope, receive, send)
            return
        auth = headers.getlist("authorization")
        if len(auth) != 1 or not secrets.compare_digest(auth[0].encode(), b"Bearer " + self.key):
            await JSONResponse(
                {"error": "Unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )(scope, receive, send)
            return
        await self.app(scope, receive, send)
