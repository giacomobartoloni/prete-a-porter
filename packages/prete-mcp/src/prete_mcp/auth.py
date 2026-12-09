"""Local-only delegated authentication; prete-chat owns identity and quota."""

import asyncio
import hashlib
import re
from contextvars import ContextVar

import httpx
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

TOKEN_PATTERN = re.compile(r"pap_mcp_[A-Za-z0-9_-]{43}")
LOCAL_HOSTS = frozenset({"localhost:8004", "127.0.0.1:8004", "[::1]:8004"})
credential: ContextVar[str | None] = ContextVar("mcp_credential_digest", default=None)


class AuthUnavailable(RuntimeError):
    """The authority could not make a trustworthy decision."""


class Authority:
    def __init__(self, base_url: str, secret: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = base_url
        self.secret = secret
        self.transport = transport

    async def authorize(self, digest: str, *, consume: bool = False) -> int:
        """Return 200, 401 (unknown/revoked/expired), or 429 (quota exhausted).

        No retries: an interrupted admission response may already have charged quota.
        """
        try:
            async with asyncio.timeout(5):
                async with httpx.AsyncClient(
                    base_url=self.base_url, headers={"Authorization": f"Bearer {self.secret}"},
                    timeout=4, follow_redirects=False, trust_env=False, transport=self.transport,
                ) as client:
                    response = await client.post("/internal/mcp/authorize",
                                                 json={"digest": digest, "consume": consume})
        except (httpx.HTTPError, TimeoutError):
            raise AuthUnavailable() from None
        if response.status_code == 200:
            try:
                payload = response.json()
            except ValueError:
                raise AuthUnavailable() from None
            if not isinstance(payload, dict) or payload.get("ok") is not True:
                raise AuthUnavailable()
            return 200
        if response.status_code == 401 or (consume and response.status_code == 429):
            return response.status_code
        raise AuthUnavailable()


class MCPAuth:
    """Authenticate every MCP request before dispatch. Not an OAuth server."""

    def __init__(self, app: ASGIApp, authority: Authority) -> None:
        self.app = app
        self.authority = authority

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] == "/health":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        hosts = headers.getlist("host")
        origins = headers.getlist("origin")
        if (len(hosts) != 1 or hosts[0] not in LOCAL_HOSTS
                or (origins and origins != [f"http://{hosts[0]}"])):
            await JSONResponse({"error": "Invalid Host or Origin"}, status_code=403)(scope, receive, send)
            return
        values = headers.getlist("authorization")
        token = values[0][7:] if len(values) == 1 and values[0].startswith("Bearer ") else ""
        if not TOKEN_PATTERN.fullmatch(token):
            await self._reject(scope, receive, send)
            return
        digest = hashlib.sha256(token.encode("ascii")).hexdigest()
        try:
            status = await self.authority.authorize(digest)
        except AuthUnavailable:
            await JSONResponse({"error": "Authentication unavailable"}, status_code=503)(scope, receive, send)
            return
        if status != 200:
            await self._reject(scope, receive, send)
            return
        context = credential.set(digest)
        try:
            await self.app(scope, receive, send)
        finally:
            credential.reset(context)

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send) -> None:
        await JSONResponse(
            {"error": "Unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"},
        )(scope, receive, send)
