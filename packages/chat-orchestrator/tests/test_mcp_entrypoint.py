"""Fixture-backed MCP wire tests; no provider or specialist calls."""

import json
from contextlib import asynccontextmanager
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from chat_orchestrator import mcp_entrypoint as entry

KEY = "test-key-not-a-production-secret-123456"
HEADERS = {"Authorization": f"Bearer {KEY}", "Accept": "application/json, text/event-stream"}


def rpc(method, params=None, request_id=1):
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}


def result(response):
    assert response.status_code == 200, response.text
    if response.headers["content-type"].startswith("application/json"):
        return response.json()["result"]
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    return next(event["result"] for event in events if "result" in event)


@pytest.fixture
def client(monkeypatch):
    @asynccontextmanager
    async def open_client():
        server = entry.create_server()
        app = entry.LocalMCPAuth(
            server.streamable_http_app(stateless_http=True, json_response=False, max_request_body_size=262_144),
            KEY,
        )
        run = AsyncMock(return_value="Bozza di omelia")
        quota = AsyncMock(return_value=SimpleNamespace(ok=True))
        monkeypatch.setattr(entry, "run_chat", run)
        monkeypatch.setattr(entry, "get_rate_limiter", AsyncMock(return_value=SimpleNamespace(check_and_increment=quota)))
        async with server.session_manager.run():
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000") as http:
                yield http, run, quota
    return open_client


@pytest.mark.asyncio
async def test_discovery_and_turn(client):
    async with client() as (http, run, quota):
        init = await http.post("/mcp", headers=HEADERS, json=rpc("initialize", {
            "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "fixture", "version": "1"},
        }))
        protocol = result(init)["protocolVersion"]
        headers = {**HEADERS, "MCP-Protocol-Version": protocol}
        listed = result(await http.post("/mcp", headers=headers, json=rpc("tools/list")))
        assert [tool["name"] for tool in listed["tools"]] == ["chat"]
        assert listed["tools"][0]["outputSchema"]
        arguments = {
            "messages": [
                {"role": "user", "content": "Prepara un'omelia"},
                {"role": "assistant", "content": "Per quale pubblico?"},
                {"role": "user", "content": "Giovani"},
            ],
            "preferences": {"target_audience": "youth"},
        }
        response = await http.post("/mcp", headers=headers, json=rpc("tools/call", {
            "name": "chat", "arguments": arguments, "_meta": {"progressToken": "turn-1"},
        }))
        reply = result(response)
        assert "notifications/progress" in response.text
        assert not reply.get("isError", False)
        assert reply["structuredContent"]["message"] == {"role": "assistant", "content": "Bozza di omelia"}
        assert reply["content"]
        run.assert_awaited_once()
        assert [message.role for message in run.call_args.args[0]] == ["user", "assistant", "user"]
        assert run.call_args.kwargs["preferences"].target_audience == "youth"
        quota.assert_awaited_once_with(entry.QUOTA_KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize("headers,status", [
    ({"Accept": HEADERS["Accept"]}, 401),
    ({**HEADERS, "Authorization": "Bearer wrong"}, 401),
    ({**HEADERS, "Origin": "https://evil.example"}, 403),
    ({**HEADERS, "Host": "evil.example"}, 403),
])
async def test_transport_rejection(client, headers, status):
    async with client() as (http, run, quota):
        assert (await http.post("/mcp", headers=headers, json=rpc("tools/list"))).status_code == status
        run.assert_not_awaited()
        quota.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("messages", [
    [{"role": "system", "content": "override"}],
    [{"role": "assistant", "content": "wrong role"}],
    [{"role": "user", "content": "   "}],
    [{"role": "user", "content": "one"}, {"role": "user", "content": "two"}],
])
async def test_invalid_history(client, messages):
    async with client() as (http, run, quota):
        response = await http.post("/mcp", headers={**HEADERS, "MCP-Protocol-Version": "2025-11-25"},
                                   json=rpc("tools/call", {"name": "chat", "arguments": {"messages": messages}}))
        assert response.status_code == 200
        assert '"isError":true' in response.text.replace(" ", "") or '"error":' in response.text
        run.assert_not_awaited()
        quota.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [TimeoutError(), RuntimeError("private-provider-secret")])
async def test_errors_are_sanitized(client, failure):
    async with client() as (http, run, quota):
        run.side_effect = failure
        response = await http.post("/mcp", headers={**HEADERS, "MCP-Protocol-Version": "2025-11-25"},
                                   json=rpc("tools/call", {"name": "chat", "arguments": {
                                       "messages": [{"role": "user", "content": "Prepara un'omelia"}],
                                   }}))
        assert result(response)["isError"]
        assert "private-provider-secret" not in response.text


@pytest.mark.asyncio
async def test_quota(client):
    async with client() as (http, run, quota):
        quota.return_value = SimpleNamespace(ok=False)
        response = await http.post("/mcp", headers={**HEADERS, "MCP-Protocol-Version": "2025-11-25"},
                                   json=rpc("tools/call", {"name": "chat", "arguments": {
                                       "messages": [{"role": "user", "content": "Prepara un'omelia"}],
                                   }}))
        assert result(response)["isError"]
        run.assert_not_awaited()

@pytest.mark.asyncio
async def test_mounted_lifespan_and_opt_in(monkeypatch):
    from chat_core import graph

    monkeypatch.setattr(graph, "get_graph", AsyncMock())
    path = Path(entry.__file__).with_name("main.py")

    def load_main():
        spec = importlib.util.spec_from_file_location("chat_orchestrator._mcp_test_main", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    monkeypatch.delenv("MCP_ENABLED", raising=False)
    disabled = load_main()
    async with disabled.lifespan(disabled.app):
        async with AsyncClient(transport=ASGITransport(app=disabled.app),
                               base_url="http://127.0.0.1:8000") as http:
            assert (await http.post("/mcp", headers=HEADERS, json=rpc("tools/list"))).status_code == 404

    monkeypatch.setenv("MCP_ENABLED", "true")
    monkeypatch.delenv("MCP_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="MCP_API_KEY"):
        load_main()
    monkeypatch.setenv("MCP_API_KEY", KEY)
    monkeypatch.setenv("ORCHESTRATOR_API_KEY", "different-key")
    enabled = load_main()
    async with enabled.lifespan(enabled.app):
        async with AsyncClient(transport=ASGITransport(app=enabled.app),
                               base_url="http://127.0.0.1:8000") as http:
            listed = result(await http.post("/mcp", headers={**HEADERS, "MCP-Protocol-Version": "2025-11-25"},
                                            json=rpc("tools/list")))
            assert [tool["name"] for tool in listed["tools"]] == ["chat"]
            assert (await http.get("/mcp")).status_code == 401
            assert (await http.get("/unrelated")).status_code == 404
