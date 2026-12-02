"""Exercise production SDK wiring without an external provider."""

import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from liturgy_agent.sdk import create_liturgy_app

URL = "http://liturgy.test"
AUTH = ("fixture", "fixture-password")


@pytest.fixture
def credentials(monkeypatch):
    monkeypatch.setenv("A2A_BASIC_AUTH_USERNAME", AUTH[0])
    monkeypatch.setenv("A2A_BASIC_AUTH_PASSWORD", AUTH[1])
    monkeypatch.delenv("A2A_ALLOW_UNAUTHENTICATED", raising=False)


def rpc(operation, params):
    return {"jsonrpc": "2.0", "id": uuid4().hex, "method": "SendMessage",
            "params": {"message": {"messageId": uuid4().hex, "role": "ROLE_USER",
                                   "parts": [{"data": {"operation": operation, **params}}]}}}


@pytest.mark.asyncio
async def test_auth_validation_and_domain_dispatch(credentials):
    handler = AsyncMock(return_value={"status": "success", "data": {"sample": True}})
    app = create_liturgy_app(handler, agent_url=URL)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL) as http:
            assert (await http.get("/health")).status_code == 200
            assert (await http.get("/.well-known/agent-card.json")).status_code == 401
            assert (await http.get("/.well-known/agent-card.json", auth=("fixture", "wrong"))).status_code == 401
            card = (await http.get("/.well-known/agent-card.json", auth=AUTH)).json()
            assert card["securitySchemes"]["basic"]["httpAuthSecurityScheme"]["scheme"] == "Basic"
            assert (await http.post("/", json=rpc("get_readings", {}))).status_code == 401
            assert (await http.post("/", auth=("fixture", "wrong"), json=rpc("get_readings", {}))).status_code == 401

            async def send(operation, params):
                response = await http.post("/", auth=AUTH, headers={"A2A-Version": "1.0"},
                                           json=rpc(operation, params))
                assert response.status_code == 200
                return response.json()["result"]["message"]["parts"][0]["data"]

            assert await send("get_readings", {"occasion": "mass", "date": "2026-02-30"}) == {
                "status": "error", "error": "invalid_request",
            }
            handler.assert_not_awaited()
            assert await send("get_readings", {"occasion": "MASS", "date": "2026-05-19"}) == {
                "status": "success", "data": {"sample": True},
            }
            handler.assert_awaited_once_with("get_readings", {"occasion": "mass", "date": "2026-05-19"})


@pytest.mark.asyncio
async def test_unsupported_media_type_uses_standard_rpc_error(credentials):
    handler = AsyncMock()
    app = create_liturgy_app(handler, agent_url=URL)
    request = {
        "jsonrpc": "2.0", "id": "unsupported-media", "method": "SendMessage",
        "params": {"message": {"messageId": "unsupported-media", "role": "ROLE_USER",
                   "parts": [{"raw": "dGNr", "mediaType": "application/x-unsupported-test"}]}},
    }
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH) as http:
            response = await http.post("/", headers={"A2A-Version": "1.0"}, json=request)

    assert response.status_code == 200
    assert response.json()["error"]["code"] == -32005
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_expected_deadline_and_unexpected_failure_are_distinct(credentials, caplog):
    async def handler(operation, params):
        if params["occasion"] == "mass":
            await asyncio.Future()
        raise RuntimeError("private-upstream-detail")

    app = create_liturgy_app(handler, agent_url=URL, timeout=0.02)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH) as http:
            headers = {"A2A-Version": "1.0"}
            response = await http.post("/", headers=headers, json=rpc("get_readings", {"occasion": "mass"}))
            assert response.json()["result"]["message"]["parts"][0]["data"] == {
                "status": "error", "error": "deadline_exceeded",
            }
            response = await http.post("/", headers=headers, json=rpc("get_readings", {"occasion": "marriage"}))
            assert response.json()["error"]["code"] == -32603
            assert "private-upstream-detail" not in response.text
            assert "private-upstream-detail" not in caplog.text
            tasks = await http.post("/", headers=headers, json={
                "jsonrpc": "2.0", "id": "list", "method": "ListTasks", "params": {},
            })
            assert len(tasks.json()["result"]["tasks"]) == 1
            assert tasks.json()["result"]["tasks"][0]["status"]["state"] == "TASK_STATE_FAILED"


def test_partial_or_missing_auth_fails_closed(monkeypatch):
    monkeypatch.delenv("A2A_BASIC_AUTH_USERNAME", raising=False)
    monkeypatch.delenv("A2A_BASIC_AUTH_PASSWORD", raising=False)
    monkeypatch.delenv("A2A_ALLOW_UNAUTHENTICATED", raising=False)
    with pytest.raises(ValueError):
        create_liturgy_app(AsyncMock(), agent_url=URL)
    monkeypatch.setenv("A2A_ALLOW_UNAUTHENTICATED", "true")
    monkeypatch.setenv("A2A_BASIC_AUTH_USERNAME", "fixture")
    with pytest.raises(ValueError):
        create_liturgy_app(AsyncMock(), agent_url=URL)
    monkeypatch.delenv("A2A_BASIC_AUTH_USERNAME")
    create_liturgy_app(AsyncMock(), agent_url=URL)
