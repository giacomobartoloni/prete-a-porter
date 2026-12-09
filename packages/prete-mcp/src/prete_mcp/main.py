"""Standalone ASGI adapter. No dependency on Chainlit or chat-orchestrator."""

import os

from .auth import Authority, MCPAuth
from .server import create_server


def create_app(authority: Authority):
    server = create_server(authority)
    return MCPAuth(server.streamable_http_app(
        stateless_http=True, json_response=False, max_request_body_size=262_144,
    ), authority)


def app_factory():
    secret = os.getenv("MCP_INTERNAL_KEY", "")
    if len(secret) < 32 or not secret.isascii() or any(ch.isspace() for ch in secret):
        raise RuntimeError("MCP_INTERNAL_KEY must be an ASCII token of at least 32 characters")
    url = os.getenv("MCP_AUTH_URL", "http://prete-chat:8000")
    if url not in {"http://prete-chat:8000", "http://127.0.0.1:8000"}:
        raise RuntimeError("MCP_AUTH_URL must target the local prete-chat authority")
    return create_app(Authority(url, secret))
