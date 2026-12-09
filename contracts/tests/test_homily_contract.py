"""
Contract tests for Homily Agent A2A methods.

Tests verify that the homily agent complies with the standard A2A protocol
specification defined in contracts/homily-agent-contract.json.
Required generate/refine/adjust checks use local fixture data / TEST_MODE and
fail when the agent is unavailable (not optional_live).
"""

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
import pytest

from conftest import MOCK_LITURGICAL_DATA, a2a_auth_headers
from test_liturgy_contract import extract_reply, request_payload
from models import GenerateRequestContract, HomilySuccessContract, ReadingsErrorContract, RefineRequestContract, inline_schema


# Configuration from contract
HOMILY_AGENT_URL = os.environ.get("A2A_HOMILY_URL", "http://localhost:8002")
HOMILY_AGENT_ENDPOINT = ""
CONTRACT_PATH = Path(__file__).parent.parent / "homily-agent-contract.json"


def load_contract() -> Dict[str, Any]:
    """Load the homily agent contract specification."""
    with open(CONTRACT_PATH) as f:
        return json.load(f)


def is_agent_available() -> bool:
    """Check if the homily agent is available."""
    try:
        response = httpx.get(f"{HOMILY_AGENT_URL}/health", timeout=5.0)
        return response.status_code == 200
    except (httpx.ConnectError, httpx.TimeoutException):
        return False


def require_homily_agent() -> None:
    """Fail required live checks when the homily agent is unavailable."""
    if not is_agent_available():
        pytest.fail(f"Homily agent not running at {HOMILY_AGENT_URL}")


@pytest.fixture
def contract() -> Dict[str, Any]:
    """Load the contract specification."""
    return load_contract()


@pytest.fixture
def http_client() -> httpx.Client:
    """Create an HTTP client for A2A requests."""
    return httpx.Client(timeout=120.0, headers=a2a_auth_headers())


def make_message_send(
    cmd_method: str,
    cmd_params: Optional[Dict[str, Any]] = None,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """Make an independent native A2A 1.0 request."""
    payload = request_payload(cmd_method, cmd_params)
    with_cls = client or httpx.Client(timeout=120.0, headers=a2a_auth_headers())
    try:
        response = with_cls.post(f"{HOMILY_AGENT_URL}/", headers={"A2A-Version": "1.0"}, json=payload)
        response.raise_for_status()
        return response.json()
    finally:
        if client is None:
            with_cls.close()


class TestHomilyAgentContract:
    """Contract tests for homily agent A2A methods."""

    def test_agent_card_and_health(self, http_client: httpx.Client):
        require_homily_agent()
        assert httpx.get(HOMILY_AGENT_URL + "/.well-known/agent-card.json").status_code == 401
        response = http_client.get(HOMILY_AGENT_URL + "/.well-known/agent-card.json")
        assert response.status_code == 200
        card = response.json()
        assert card["supportedInterfaces"][0]["protocolVersion"] == "1.0"
        assert card["supportedInterfaces"][0]["protocolBinding"] == "JSONRPC"
        assert {skill["id"] for skill in card["skills"]} == {"generate", "refine", "adjust_tone"}

    def test_generate_format(self, http_client: httpx.Client):
        """Verify homily.generate returns correct format via message/send."""
        require_homily_agent()
        data = make_message_send("generate", {
            "liturgical_data": MOCK_LITURGICAL_DATA,
            "occasion": "mass",
            "preferences": {"target_audience": "youth", "tone": "conversational", "length": "short"},
            "references": [{"source": "CCC", "locator": {"paragraph": 2629}}],
        }, client=http_client)

        reply = extract_reply(data)
        if "error" in reply:
            pytest.fail(f"Generate error: {reply.get('error')}")

        result = HomilySuccessContract.model_validate(reply)
        assert result.data.homily.occasion == "mass"
        assert result.data.homily.liturgical_date == MOCK_LITURGICAL_DATA["date"]

    def test_refine_format(self, http_client: httpx.Client):
        """Verify homily.refine returns correct format via message/send."""
        require_homily_agent()
        data = make_message_send("refine", {
            "liturgical_data": MOCK_LITURGICAL_DATA,
            "occasion": "mass",
            "existing_draft": "Brothers and sisters, today we reflect on faith...",
            "preferences": {"tone": "formal"},
            "references": [],
        }, client=http_client)

        reply = extract_reply(data)
        if "error" in reply:
            pytest.fail(f"Refine error: {reply.get('error')}")

        result = HomilySuccessContract.model_validate(reply)
        assert result.data.homily.occasion == "mass"
        assert result.data.homily.liturgical_date == MOCK_LITURGICAL_DATA["date"]

    def test_adjust_tone_format(self, http_client: httpx.Client):
        """Verify homily.adjust_tone returns correct format via message/send."""
        require_homily_agent()
        data = make_message_send("adjust_tone", {
            "liturgical_data": MOCK_LITURGICAL_DATA,
            "occasion": "mass",
            "existing_draft": "Brothers and sisters, today we reflect on the Gospel...",
            "preferences": {"tone": "conversational", "target_audience": "youth", "length": "short"},
        }, client=http_client)

        reply = extract_reply(data)
        if "error" in reply:
            pytest.fail(f"Tone adjustment error: {reply.get('error')}")

        result = HomilySuccessContract.model_validate(reply)
        assert result.data.homily.occasion == "mass"
        assert result.data.homily.liturgical_date == MOCK_LITURGICAL_DATA["date"]


class TestHomilyContractDefinition:
    """Tests that validate the contract JSON definition itself (no agent needed)."""

    def test_contract_occasion_enum_uses_marriage(self):
        """Verify homily.generate occasion enum uses 'marriage' not 'wedding'."""
        contract = load_contract()
        generate = next(m for m in contract["operations"] if m["name"] == "generate")
        occasion_enum = generate["params"]["properties"]["occasion"]["enum"]
        assert "marriage" in occasion_enum
        assert "wedding" not in occasion_enum

    def test_contract_refine_accepts_occasion(self):
        """Verify homily.refine has optional occasion field."""
        contract = load_contract()
        refine = next(m for m in contract["operations"] if m["name"] == "refine")
        assert "occasion" in refine["params"]["properties"]

    @pytest.mark.parametrize("name", ["generate", "refine", "adjust_tone"])
    def test_consumer_visible_shapes(self, name):
        # These assertions intentionally duplicate the consumer-visible contract.
        # Do not weaken to generic dict assertions; they are a drift guard.
        contract = load_contract()
        assert contract["transport"]["endpoint"] == "/"
        method = next(m for m in contract["operations"] if m["name"] == name)
        preferences = method["params"]["properties"]["preferences"]["properties"]
        assert set(preferences) == {"target_audience", "tone", "length", "themes", "metaphors", "analogies", "parables", "target_word_count", "max_word_count", "instructions"}
        required = set(method["params"]["required"])
        assert "liturgical_data" in required
        assert "references" not in required
        selector = method["params"]["properties"]["references"]["anyOf"][0]
        assert selector["maxItems"] == 8
        assert set(selector["items"]["properties"]) == {"source", "locator"}
        if name != "generate":
            assert "existing_draft" in required
        data = method["returns"]["oneOf"][0]["properties"]["data"]["properties"]
        assert set(data["homily"]["properties"]) == {"introduction", "reading_reflection", "practical_application", "conclusion", "occasion", "liturgical_date"}
        assert data["sources"]["items"]["type"] == "string"
        assert set(data) == {"homily", "sources", "length_warning"}
        assert "length_warning" not in method["returns"]["oneOf"][0]["properties"]["data"]["required"]

    @pytest.mark.parametrize("name", ["generate", "refine", "adjust_tone"])
    def test_schemas_and_examples_match_independent_consumers(self, name):
        contract = load_contract()
        assert set(contract["error_codes"]) == {"-32601", "-32602", "-32603"}
        method = next(m for m in contract["operations"] if m["name"] == name)
        assert method["errors"] == [
            {"status": "error", "error": "invalid_request"},
            {"status": "error", "error": "deadline_exceeded"},
            {"status": "error", "error": "agent_busy"},
            {"status": "error", "error": "output_token_limit"},
            {"status": "error", "error": "invalid_model_output"},
        ]
        request_model = GenerateRequestContract if name == "generate" else RefineRequestContract
        assert method["params"] == inline_schema(request_model)
        assert method["returns"] == {
            "oneOf": [inline_schema(HomilySuccessContract), inline_schema(ReadingsErrorContract)]
        }
        for label, example in method["examples"].items():
            if label.startswith("request"):
                request = dict(example["request"])
                assert request.pop("operation") == name
                request_model.model_validate(request)
            elif example["result"].get("status") == "error":
                ReadingsErrorContract.model_validate(example["result"])
            else:
                HomilySuccessContract.model_validate(example["result"])


class TestHomilyAgentErrorHandling:
    """Tests for error handling in homily agent."""

    def test_missing_liturgical_data_returns_error(self, http_client: httpx.Client):
        """Verify that missing required params returns an error."""
        require_homily_agent()
        data = make_message_send("generate", {}, client=http_client)
        reply = extract_reply(data)
        assert "error" in reply

    def test_unknown_method_returns_error(self, http_client: httpx.Client):
        """Verify that calling a non-existent method returns an error."""
        require_homily_agent()
        data = make_message_send("nonexistent", {}, client=http_client)
        reply = extract_reply(data)
        assert "error" in reply

    @pytest.mark.parametrize("method,params", [
        ("unknown", {}),
        ("generate", {}),
        ("refine", {"liturgical_data": MOCK_LITURGICAL_DATA}),
        ("adjust_tone", {"liturgical_data": MOCK_LITURGICAL_DATA}),
    ])
    def test_domain_errors_are_sanitized(self, http_client, method, params):
        require_homily_agent()
        reply = extract_reply(make_message_send(method, params, client=http_client))
        assert reply == {"status": "error", "error": "invalid_request"}

    def test_legacy_rpc_and_malformed_wire_rejected(self, http_client):
        require_homily_agent()
        for method, params, code in [
            ("homily.generate", {}, -32601), ("SendMessage", {}, -32602),
        ]:
            response = http_client.post(HOMILY_AGENT_URL.rstrip("/") + "/",
                headers={"A2A-Version": "1.0"},
                json={"jsonrpc": "2.0", "id": "invalid", "method": method, "params": params})
            assert response.status_code == 200
            assert response.json()["error"]["code"] == code


def test_precise_homily_preferences_accept_limits_and_reject_bad_input():
    from pydantic import ValidationError
    from models import PreferencesContract
    parsed=PreferencesContract(target_word_count=200,max_word_count=200,instructions="Sostituisci la scuola con una lite tra fratelli")
    assert parsed.target_word_count==200
    assert parsed.max_word_count==200
    assert parsed.instructions=="Sostituisci la scuola con una lite tra fratelli"
    for invalid in [49,3001,True]:
        with pytest.raises(ValidationError):
            PreferencesContract(target_word_count=invalid)
        with pytest.raises(ValidationError):
            PreferencesContract(max_word_count=invalid)
    with pytest.raises(ValidationError):
        PreferencesContract(instructions="x"*4001)
