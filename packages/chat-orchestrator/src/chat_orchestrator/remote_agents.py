"""Trusted one-shot SDK calls from the supervisor's explicit tools."""

import asyncio
from typing import Any

import httpx
from a2a.client import A2ACardResolver, ClientConfig, create_client

from a2a_protocol.sdk_messages import InvalidAgentResult, send_direct
from a2a_protocol.server import resolve_basic_auth_credentials


async def request_agent(agent_url: str, payload: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    """Resolve the configured agent without forwarding credentials to other origins."""
    base = httpx.URL(agent_url.rstrip("/") + "/")
    if (
        base.scheme not in ("http", "https") or not base.host
        or base.username or base.password or base.path != "/" or base.query or base.fragment
    ):
        raise ValueError("Invalid configured A2A agent URL")
    username, password = resolve_basic_auth_credentials()
    auth = (username, password) if username is not None and password is not None else None
    async with asyncio.timeout(timeout):
        async with httpx.AsyncClient(
            auth=auth, timeout=timeout, follow_redirects=False, trust_env=False,
        ) as http:
            card = await A2ACardResolver(http, str(base)).get_agent_card()
            if len(card.supported_interfaces) != 1:
                raise InvalidAgentResult("Expected one configured A2A interface")
            interface = card.supported_interfaces[0]
            if (
                interface.protocol_binding != "JSONRPC" or interface.protocol_version != "1.0"
                or httpx.URL(interface.url) != base
            ):
                raise InvalidAgentResult("Agent Card interface does not match configured endpoint")
            client = await create_client(card, ClientConfig(
                httpx_client=http, streaming=False, polling=False,
                supported_protocol_bindings=["JSONRPC"],
            ))
            async with client:
                return await send_direct(client, payload)
