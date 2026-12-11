"""Real HTTP boundary across isolated package environments, with only the LLM mocked."""

import asyncio
import json
import os
import re
from unittest.mock import AsyncMock

import httpx
import pytest

from prete_mcp import server
from prete_mcp.auth import Authority
from prete_mcp.main import create_app

pytestmark = pytest.mark.skipif(os.getenv("MCP_CROSS_TEST") != "true", reason="requires mounted prete-chat fixture")


def result(response):
    assert response.status_code == 200
    if response.headers["content-type"].startswith("application/json"):
        return response.json()["result"]
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    return next(event["result"] for event in events if "result" in event)


async def request(client, key, method, params, request_id):
    headers = {
        "Authorization": f"Bearer {key}",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": method,
    }
    if "name" in params:
        headers["Mcp-Name"] = params["name"]
    params = {**params, "_meta": {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {},
        "io.modelcontextprotocol/clientInfo": {"name": "cross-fixture", "version": "1"},
    }}
    return await client.post("/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": request_id, "method": method, "params": params,
    })


@pytest.mark.asyncio
async def test_actual_sdk_delegates_real_account_admission(monkeypatch):
    base = os.environ["PRETE_CHAT_URL"]
    secret = os.environ["MCP_INTERNAL_KEY"]
    run = AsyncMock(return_value="Bozza fixture")
    monkeypatch.setattr(server, "run_chat", run)
    async with httpx.AsyncClient(base_url=base, timeout=10, trust_env=False) as browser:
        login = await browser.post("/login", data={
            "username": "cross-mcp@example.test", "password": "fixture-only-password",
        })
        assert login.status_code == 200
        tokens = []
        for name in ("Cross 1", "Cross 2"):
            response = await browser.post("/account/api-keys", headers={"Origin": base},
                                          data={"name": name, "days": 90})
            assert response.status_code == 200
            tokens.append(re.search(r"pap_mcp_[A-Za-z0-9_-]{43}", response.text).group())

        app = create_app(Authority(base, secret))
        async with app.app.router.lifespan_context(app.app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8004",
            ) as mcp:
                for key in tokens:
                    assert [tool["name"] for tool in result(await request(mcp, key, "tools/list", {}, 1))["tools"]] == ["chat"]
                invalid = {"name": "chat", "arguments": {"messages": []}}
                assert result(await request(mcp, tokens[0], "tools/call", invalid, 2))["isError"]
                args = {"name": "chat", "arguments": {"messages": [{"role": "user", "content": "Bozza"}]}}
                responses = await asyncio.gather(*(request(mcp, key, "tools/call", args, i)
                                                   for i, key in enumerate(tokens, 3)))
                assert all(result(response)["structuredContent"]["message"]["content"] == "Bozza fixture"
                           for response in responses)
                assert run.await_count == 2
                assert result(await request(mcp, tokens[0], "tools/call", args, 5))["isError"]
                assert run.await_count == 2
                listed = await browser.get("/account/api-keys")
                path = re.search(r"/account/api-keys/[0-9a-f-]+/revoke", listed.text).group()
                assert (await browser.post(path, headers={"Origin": base})).status_code == 303
                statuses = [(await request(mcp, key, "tools/list", {}, 6)).status_code for key in tokens]
                assert sorted(statuses) == [200, 401]
