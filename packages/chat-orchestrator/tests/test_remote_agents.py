"""Official SDK client tests with a deterministic HTTP transport."""

import json
from unittest.mock import AsyncMock

import httpx
import pytest

from a2a_protocol.sdk_messages import InvalidAgentResult
from chat_orchestrator import remote_agents, tools

URL = "http://liturgy.test"
CARD_PATH = "/.well-known/agent-card.json"


@pytest.fixture
def credentials(monkeypatch):
    monkeypatch.setenv("A2A_BASIC_AUTH_USERNAME", "fixture")
    monkeypatch.setenv("A2A_BASIC_AUTH_PASSWORD", "fixture-password")
    monkeypatch.setenv("A2A_LITURGY_URL", URL)
    monkeypatch.delenv("A2A_ALLOW_UNAUTHENTICATED", raising=False)


def card(url=URL + "/"):
    return {
        "name": "Liturgy", "description": "Fixture", "version": "1.0.0",
        "supportedInterfaces": [{"url": url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}],
        "capabilities": {}, "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": [{"id": "get_readings", "name": "Readings", "description": "Fixture", "tags": ["test"]}],
    }


def install_transport(monkeypatch, handler):
    original = httpx.AsyncClient

    def factory(**kwargs):
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(remote_agents.httpx, "AsyncClient", factory)


@pytest.mark.asyncio
async def test_actual_sdk_client_and_tool_contract(credentials, monkeypatch):
    seen = []

    def handler(request):
        assert request.url.host == "liturgy.test"
        assert request.headers["authorization"].startswith("Basic ")
        if request.url.path == CARD_PATH:
            return httpx.Response(200, json=card())
        body = json.loads(request.content)
        assert body["method"] == "SendMessage"
        assert request.headers["A2A-Version"] == "1.0"
        message = body["params"]["message"]
        assert message["role"] == "ROLE_USER"
        data = message["parts"][0]["data"]
        seen.append(data)
        if data["operation"] == "get_readings":
            result = {"status": "success", "data": {"sample": True}, "source": "web"}
        else:
            result = {"status": "success", "occasion": "marriage",
                      "lectionary": {"marriage": {}}, "readings_count": 1}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {
            "message": {"messageId": "reply", "role": "ROLE_AGENT", "parts": [{"data": result}]},
        }})

    install_transport(monkeypatch, handler)
    assert (await tools.request_liturgical_data("mass", "2026-05-19"))["status"] == "success"
    lectionary = await tools.get_lectionary_options("marriage")
    assert lectionary == {"occasion": "marriage", "lectionary": {"marriage": {}}, "readings_count": 1}
    assert seen == [
        {"operation": "get_readings", "occasion": "mass", "date": "2026-05-19"},
        {"operation": "get_lectionary", "occasion": "marriage"},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("interface", ["http://other.test/", "http://liturgy.test/other", "https://liturgy.test/"])
async def test_card_cannot_redirect_credentials(credentials, monkeypatch, interface):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json=card(interface))

    install_transport(monkeypatch, handler)
    with pytest.raises(InvalidAgentResult):
        await remote_agents.request_agent(URL, {"operation": "get_readings"}, timeout=2)
    assert seen == [URL + CARD_PATH]


@pytest.mark.asyncio
async def test_http_redirect_not_followed(credentials, monkeypatch):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://other.test/agent-card.json"})

    install_transport(monkeypatch, handler)
    with pytest.raises(Exception):
        await remote_agents.request_agent(URL, {"operation": "get_readings"}, timeout=2)
    assert seen == [URL + CARD_PATH]


@pytest.mark.asyncio
async def test_domain_rejection_is_not_success(credentials, monkeypatch):
    monkeypatch.setattr(remote_agents, "request_agent", AsyncMock(return_value={
        "status": "error", "error": "invalid_request",
    }))
    result = await tools.request_liturgical_data("mass", "bad-date")
    assert result == {"status": "error", "error": "invalid_request"}
