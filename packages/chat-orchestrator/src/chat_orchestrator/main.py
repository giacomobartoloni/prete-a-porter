"""
Chat Orchestrator — WebSocket server for agent coordination.

Coordinates liturgy-agent and homily-agent via A2A protocol.
"""

import logging
import os
import time
from collections import defaultdict
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.routing import Route

from .api.v1 import router as openai_router
from .error_handlers import register_exception_handlers
from chat_core.graph import get_graph
from .routes import chat_websocket, correlation_id_middleware, health

logger = logging.getLogger(__name__)

# Disabled by default; no MCP SDK initialization on the existing path.
mcp_server = None
mcp_route = None
if os.getenv("MCP_ENABLED", "false").lower() == "true":
    from .mcp_entrypoint import LocalMCPAuth, create_server

    mcp_key = os.getenv("MCP_API_KEY", "")
    if len(mcp_key) < 32 or not mcp_key.isascii() or any(ch.isspace() for ch in mcp_key):
        raise RuntimeError("MCP_API_KEY must be an ASCII token of at least 32 characters")
    if mcp_key == os.getenv("ORCHESTRATOR_API_KEY"):
        raise RuntimeError("MCP_API_KEY must differ from ORCHESTRATOR_API_KEY")
    mcp_server = create_server()
    mcp_app = mcp_server.streamable_http_app(
        stateless_http=True, json_response=False, max_request_body_size=262_144,
    )
    mcp_route = Route("/mcp", endpoint=LocalMCPAuth(mcp_app, mcp_key), methods=["GET", "POST", "DELETE"])


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan: build the graph on startup."""
    await get_graph()
    if mcp_server is None:
        yield
    else:
        async with mcp_server.session_manager.run():
            yield


limiter = Limiter(key_func=get_remote_address)

app = FastAPI(lifespan=lifespan)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
register_exception_handlers(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=os.environ.get("CORS_ORIGINS", "http://localhost:3000").split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.middleware("http")(correlation_id_middleware)

app.include_router(openai_router)
if mcp_route is not None:
    app.router.routes.append(mcp_route)

# Rate limit health endpoint
@app.get("/health")
@limiter.limit("30/minute")
async def health_limited(request: Request):
    return await health()

# Rate limiter for WebSocket — simple per-IP connection tracker
_ws_connections: dict = defaultdict(list)
WS_MAX_CONNECTIONS_PER_IP = 10
WS_WINDOW_SECONDS = 60


def check_ws_rate_limit(websocket) -> bool:
    """Check if this IP has exceeded the WebSocket connection rate."""
    client_host = websocket.client.host if websocket.client else "unknown"
    now = time.time()
    window_start = now - WS_WINDOW_SECONDS

    conns = _ws_connections[client_host]
    conns[:] = [t for t in conns if t > window_start]

    if len(conns) >= WS_MAX_CONNECTIONS_PER_IP:
        return False

    conns.append(now)
    return True

app.websocket("/ws/chat/{session_id}")(chat_websocket)


def start() -> None:
    """Start the application using Uvicorn."""
    uvicorn.run(app, host="0.0.0.0", port=8000)

if __name__ == "__main__":
    start()
