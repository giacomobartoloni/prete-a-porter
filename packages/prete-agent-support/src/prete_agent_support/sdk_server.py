"""Compose the official A2A server with the application's security policy."""

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from hmac import compare_digest

import httpx
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import add_a2a_routes_to_fastapi, create_agent_card_routes, create_jsonrpc_routes
from a2a.types import (
    AgentCapabilities, AgentCard, AgentInterface, AgentSkill, HTTPAuthSecurityScheme,
    SecurityRequirement, SecurityScheme, StringList,
)
from fastapi import FastAPI, Request, Response
from starlette.authentication import SimpleUser

from prete_agent_support.retention import BoundedTaskStore
from prete_agent_support.auth import resolve_basic_auth_credentials
from prete_agent_support.sdk_messages import JSON_MEDIA_TYPE


def create_sdk_app(
    *, executor: AgentExecutor, name: str, description: str,
    agent_url: str, skills: list[AgentSkill],
    on_close: Callable[[], Awaitable[None]] | None = None,
) -> FastAPI:
    """Expose one standard binding, bounded retention and fail-closed Basic Auth."""
    username, password = resolve_basic_auth_credentials()
    card = AgentCard(
        name=name, description=description, version="1.0.0",
        supported_interfaces=[AgentInterface(
            url=agent_url.rstrip("/") + "/", protocol_binding="JSONRPC", protocol_version="1.0",
        )],
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        default_input_modes=[JSON_MEDIA_TYPE], default_output_modes=[JSON_MEDIA_TYPE],
        skills=skills,
    )
    if username is not None and password is not None:
        card.security_schemes["basic"].CopyFrom(SecurityScheme(
            http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="Basic"),
        ))
        card.security_requirements.append(SecurityRequirement(schemes={"basic": StringList()}))
    handler = DefaultRequestHandler(
        agent_executor=executor, task_store=BoundedTaskStore(), agent_card=card,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            yield
        finally:
            try:
                await handler.aclose()
            finally:
                if on_close is not None:
                    await on_close()

    app = FastAPI(title=name, lifespan=lifespan)
    if username is not None and password is not None:
        auth = httpx.BasicAuth(username, password)
        expected = next(auth.auth_flow(httpx.Request("GET", "http://localhost"))).headers["Authorization"]

        @app.middleware("http")
        async def authenticate(request: Request, call_next):
            if request.url.path == "/health":
                return await call_next(request)
            supplied = request.headers.get("authorization", "")
            if not compare_digest(supplied.encode(), expected.encode()):
                return Response(status_code=401, headers={"WWW-Authenticate": "Basic"})
            request.scope["user"] = SimpleUser(username)
            return await call_next(request)

    @app.get("/health")
    async def health():
        return {"status": "healthy", "agent": name}

    add_a2a_routes_to_fastapi(
        app, agent_card_routes=create_agent_card_routes(card),
        jsonrpc_routes=create_jsonrpc_routes(handler, rpc_url="/"),
    )
    return app
