"""Official SDK client tests with a deterministic HTTP transport."""

import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from prete_agent_support.sdk_messages import InvalidAgentResult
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
            reading = {"reference": "fixture reference", "text": "fixture text"}
            result = {"status": "success", "source": "web", "data": {
                "date": "2026-05-19", "occasion": "mass",
                "first_reading": reading, "psalm": reading, "gospel": reading,
            }}
        else:
            result = {"status": "success", "occasion": "marriage",
                      "lectionary": {"marriage": {"occasion_name": "Marriage", "general_readings": [
                          {"id": 1, "reference": "fixture reference", "text": "fixture text",
                           "type": "First", "theme": "fixture theme"},
                      ]}}, "readings_count": 1}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {
            "message": {"messageId": "reply", "role": "ROLE_AGENT", "parts": [{"data": result}]},
        }})

    install_transport(monkeypatch, handler)
    assert (await tools.request_liturgical_data("mass", "2026-05-19"))["status"] == "success"
    lectionary = await tools.get_lectionary_options("marriage")
    assert lectionary["occasion"] == "marriage"
    assert lectionary["readings_count"] == 1
    assert type(lectionary["readings_count"]) is int
    assert type(lectionary["lectionary"]["marriage"]["general_readings"][0]["id"]) is int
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


@pytest.mark.asyncio
@pytest.mark.parametrize("count,reading_id", [(1.5, 1), (2, 1), (1, 1.5), (True, 1)])
async def test_invalid_ritual_integral_fields_are_rejected(credentials, monkeypatch, count, reading_id):
    monkeypatch.setattr(remote_agents, "request_agent", AsyncMock(return_value={
        "status": "success", "occasion": "marriage", "readings_count": count,
        "lectionary": {"marriage": {"occasion_name": "Marriage", "general_readings": [
            {"id": reading_id, "reference": "fixture", "text": "fixture text",
             "type": "First", "theme": "fixture theme"},
        ]}},
    }))
    with pytest.raises(ValueError):
        await tools.get_lectionary_options("marriage")


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_date", ["2026-10-12", "2026-10-11"])
async def test_incomplete_or_wrong_date_readings_rejected(credentials, monkeypatch, bad_date):
    reading = {"reference": "fixture", "text": "fixture text"}
    monkeypatch.setattr(remote_agents, "request_agent", AsyncMock(return_value={
        "status": "success", "source": "web",
        "data": {"date": bad_date, "occasion": "mass",
                 "first_reading": reading, "psalm": reading, "gospel": reading},
    }))
    with pytest.raises(ValueError):
        await tools.request_liturgical_data("mass", "2026-10-11")


@pytest.mark.asyncio
async def test_default_date_is_resolved_only_once(credentials, monkeypatch):
    today = Mock(side_effect=["2026-05-19", "2026-05-20"])
    monkeypatch.setattr(tools, "_today_iso", today)
    reading = {"reference": "fixture", "text": "fixture text"}
    monkeypatch.setattr(remote_agents, "request_agent", AsyncMock(return_value={
        "status": "success", "source": "web",
        "data": {"date": "2026-05-19", "occasion": "mass",
                 "first_reading": reading, "psalm": reading, "gospel": reading},
    }))
    assert (await tools.request_liturgical_data("mass"))["status"] == "success"
    today.assert_called_once_with()


@pytest.mark.asyncio
async def test_sunday_requires_second_even_with_wrong_day_kind(credentials, monkeypatch):
    reading = {"reference": "fixture", "text": "fixture text"}
    monkeypatch.setattr(remote_agents, "request_agent", AsyncMock(return_value={
        "status": "success", "source": "web",
        "data": {"date": "2026-10-11", "occasion": "mass",
                 "metadata": {"sunday_or_weekday": "Weekday"},
                 "first_reading": reading, "psalm": reading, "gospel": reading},
    }))
    with pytest.raises(ValueError):
        await tools.request_liturgical_data("mass", "2026-10-11")


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["blank_section", "missing_section", "wrong_date", "wrong_occasion", "bad_sources"])
async def test_homily_client_rejects_malformed_or_mismatched_results(credentials, monkeypatch, mutation):
    homily = {key: {"title": "fixture", "content": "fixture"} for key in
              ("introduction", "reading_reflection", "practical_application", "conclusion")}
    homily.update(occasion="mass", liturgical_date="2026-05-19")
    data = {"homily": homily, "sources": []}
    if mutation == "blank_section":
        homily["conclusion"]["content"] = " "
    elif mutation == "missing_section":
        homily.pop("conclusion")
    elif mutation == "wrong_date":
        homily["liturgical_date"] = "2026-05-20"
    elif mutation == "wrong_occasion":
        homily["occasion"] = "marriage"
    else:
        data["sources"] = [{"source": "not a string"}]
    monkeypatch.setattr(remote_agents, "request_agent", AsyncMock(return_value={
        "status": "success", "data": data,
    }))
    with pytest.raises(InvalidAgentResult):
        await remote_agents.request_homily(URL, {
            "operation": "generate", "occasion": "mass", "liturgical_data": {"date": "2026-05-19"},
        }, timeout=2)
