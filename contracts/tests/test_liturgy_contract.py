"""
Contract tests for liturgy agent A2A methods.

Tests verify A2A 1.0 native structured direct messages
against the liturgy-agent-contract.json specification.
"""

import json
import os
import pytest
from pathlib import Path
from uuid import uuid4

import httpx

from conftest import a2a_apost, a2a_post, a2a_auth_headers
from models import DailyMassResultContract, LectionaryRequestContract, LectionaryResultContract, ReadingsErrorContract, ReadingsRequestContract, RitualReadingsResultContract, inline_schema


# Load contract specification
CONTRACT_PATH = Path(__file__).parent.parent / "liturgy-agent-contract.json"
AGENT_URL = os.environ.get("A2A_LITURGY_URL", "http://localhost:8001")
AGENT_ENDPOINT = f"{AGENT_URL.rstrip('/')}/"


def load_contract() -> dict:
    """Load the liturgy agent contract specification."""
    with open(CONTRACT_PATH) as f:
        return json.load(f)


def request_payload(operation: str, params: dict | None = None) -> dict:
    return {
        "jsonrpc": "2.0", "id": uuid4().hex, "method": "SendMessage",
        "params": {"message": {
            "messageId": uuid4().hex, "role": "ROLE_USER",
            "parts": [{"data": {"operation": operation, **(params or {})}}],
        }},
    }


def extract_reply(response: dict) -> dict:
    """Independent wire consumer: no production SDK helpers."""
    assert "error" not in response, response
    result = response["result"]
    assert set(result) == {"message"}
    message = result["message"]
    assert message["role"] == "ROLE_AGENT"
    assert message["messageId"]
    assert not message.get("taskId")
    assert len(message["parts"]) == 1
    data = message["parts"][0]["data"]
    assert isinstance(data, dict)
    return data


def liturgy_call(url: str, operation: str, params: dict | None = None) -> dict:
    response = a2a_post(url.rstrip("/") + "/", headers={"A2A-Version": "1.0"},
                        json=request_payload(operation, params))
    assert response.status_code == 200
    return extract_reply(response.json())


# Fixture to check if agent is running
@pytest.fixture
def agent_available():
    """Check if liturgy agent is running on port 8001."""
    try:
        with httpx.Client(timeout=2.0) as client:
            response = client.get(f"{AGENT_URL}/health")
            return response.status_code == 200
    except (httpx.ConnectError, httpx.TimeoutException):
        return False


def require_agent_available(agent_available):
    """Fail required live checks when the liturgy agent is unavailable."""
    if not agent_available:
        pytest.fail(f"Liturgy agent not running at {AGENT_URL}")


async def make_message_send(operation: str, cmd_params: dict | None = None) -> dict:
    response = await a2a_apost(AGENT_ENDPOINT, headers={"A2A-Version": "1.0"},
                               json=request_payload(operation, cmd_params), timeout=15.0)
    assert response.status_code == 200
    return response.json()


class TestLiturgyAgentContract:
    @pytest.mark.asyncio
    async def test_agent_card_and_health(self, agent_available):
        require_agent_available(agent_available)
        async with httpx.AsyncClient() as client:
            response = await client.get(AGENT_URL + "/.well-known/agent-card.json")
            assert response.status_code == 401
            card = (await client.get(AGENT_URL + "/.well-known/agent-card.json",
                                     headers=a2a_auth_headers())).json()
        assert card["supportedInterfaces"][0]["protocolVersion"] == "1.0"
        assert card["supportedInterfaces"][0]["protocolBinding"] == "JSONRPC"
        assert {s["id"] for s in card["skills"]} == {"get_readings", "get_lectionary"}

    @pytest.mark.asyncio
    @pytest.mark.optional_live
    async def test_get_readings_format(self, agent_available):
        """Verify get_readings returns correct data format (optional live upstream)."""
        from conftest import require_optional_live

        require_optional_live()
        require_agent_available(agent_available)

        data = await make_message_send("get_readings", {"occasion": "mass"})
        reply = extract_reply(data)

        if "error" in reply:
            pytest.fail(f"Readings error: {reply.get('error')}")

        readings_result = DailyMassResultContract.model_validate(reply)
        assert readings_result.status == "success"
        assert readings_result.data is not None
        assert readings_result.data.occasion == "mass"

    @pytest.mark.asyncio
    async def test_get_lectionary_format(self, agent_available):
        """Verify get_lectionary returns correct format."""
        require_agent_available(agent_available)

        data = await make_message_send("get_lectionary", {"occasion": "marriage"})
        reply = extract_reply(data)

        if "error" in reply:
            pytest.fail(f"Lectionary error: {reply.get('error')}")

        assert reply.pop("status") == "success"
        lectionary_result = LectionaryResultContract.model_validate(reply)
        assert lectionary_result.occasion == "marriage"
        assert lectionary_result.readings_count >= 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("occasion", ["marriage", "baptism", "funeral"])
    async def test_ritual_readings_consumer_shape(self, agent_available, occasion):
        require_agent_available(agent_available)
        reply = extract_reply(await make_message_send("get_readings", {"occasion": occasion}))
        result = RitualReadingsResultContract.model_validate(reply)
        assert set(result.data.root) == {occasion}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method,params", [
        ("unknown", {}),
        ("get_readings", {}),
        ("get_readings", {"occasion": "invalid"}),
        ("get_readings", {"occasion": "mass", "date": "invalid"}),
    ])
    async def test_domain_errors_are_direct_and_sanitized(self, agent_available, method, params):
        require_agent_available(agent_available)
        reply = extract_reply(await make_message_send(method, params))
        assert reply == {"status": "error", "error": "invalid_request"}

    @pytest.mark.asyncio
    async def test_legacy_rpc_and_malformed_wire_rejected(self, agent_available):
        require_agent_available(agent_available)
        for method, params, code in [
            ("liturgy_agent.get_readings", {"occasion": "mass"}, -32601),
            ("SendMessage", {}, -32602),
        ]:
            response = await a2a_apost(AGENT_ENDPOINT, headers={"A2A-Version": "1.0"},
                                      json={"jsonrpc": "2.0", "id": "invalid", "method": method, "params": params})
            assert response.status_code == 200
            assert response.json()["error"]["code"] == code


class TestContractCompliance:
    """Tests to verify contract file is valid and complete."""

    def test_contract_file_exists(self):
        """Verify contract file exists."""
        assert CONTRACT_PATH.exists(), f"Contract file not found: {CONTRACT_PATH}"

    def test_contract_is_valid_json(self):
        """Verify contract file is valid JSON."""
        contract = load_contract()
        assert isinstance(contract, dict)

    def test_contract_has_required_fields(self):
        """Verify contract has all required fields."""
        contract = load_contract()

        assert "name" in contract
        assert "version" in contract
        assert "transport" in contract
        assert "protocol" in contract
        assert "operations" in contract

        assert contract["name"] == "liturgy-agent"
        assert contract["transport"]["type"] == "http"
        assert contract["transport"]["port"] == 8001
        assert contract["transport"]["endpoint"] == "/"
        assert contract["protocol"]["type"] == "jsonrpc"
        assert contract["protocol"]["version"] == "2.0"

    def test_contract_methods_defined(self):
        """Verify all expected methods are defined in contract."""
        contract = load_contract()
        method_names = [m["name"] for m in contract["operations"]]

        assert "get_readings" in method_names
        assert "get_lectionary" in method_names

    def test_contract_error_codes_defined(self):
        """Verify error codes are defined in contract."""
        contract = load_contract()

        assert "error_codes" in contract
        assert set(contract["error_codes"]) == {"-32601", "-32602", "-32603"}

    def test_daily_and_ritual_response_variants(self):
        # These assertions intentionally duplicate the consumer-visible contract.
        # Do not weaken to generic dict assertions; they are a drift guard.
        contract = load_contract()
        readings = next(m for m in contract["operations"] if m["name"] == "get_readings")
        assert "daily" in readings["params"]["properties"]["occasion"]["enum"]
        daily, ritual, error = readings["returns"]["oneOf"]
        fields = daily["properties"]["data"]["properties"]
        assert set(fields) == {"date", "occasion", "metadata", "first_reading", "psalm", "second_reading", "gospel", "alleluia_verse", "cached_at", "source"}
        assert ritual["properties"]["source"]["const"] == "lectionary"
        assert error["properties"]["status"]["const"] == "error"

    def test_lectionary_has_no_obsolete_bug(self):
        method = next(m for m in load_contract()["operations"] if m["name"] == "get_lectionary")
        assert "KNOWN BUG" not in json.dumps(method)
        assert "AttributeError" not in json.dumps(method)

    @pytest.mark.parametrize("name", ["get_readings", "get_lectionary"])
    def test_schemas_and_examples_match_independent_consumers(self, name):
        contract = load_contract()
        assert set(contract["error_codes"]) == {"-32601", "-32602", "-32603"}
        method = next(m for m in contract["operations"] if m["name"] == name)
        assert method["errors"] == [
            {"status": "error", "error": "invalid_request"},
            {"status": "error", "error": "deadline_exceeded"},
        ]
        request_model = ReadingsRequestContract if name == "get_readings" else LectionaryRequestContract
        assert method["params"] == inline_schema(request_model)
        if name == "get_readings":
            expected = {"oneOf": [inline_schema(model) for model in
                        (DailyMassResultContract, RitualReadingsResultContract, ReadingsErrorContract)]}
        else:
            success = inline_schema(LectionaryResultContract)
            success["properties"]["status"] = {"const": "success", "type": "string"}
            success["required"] = ["status", *success["required"]]
            expected = {"oneOf": [success, inline_schema(ReadingsErrorContract)]}
        assert method["returns"] == expected
        for label, example in method["examples"].items():
            if label.startswith("request"):
                request = dict(example["request"])
                assert request.pop("operation") == name
                request_model.model_validate(request)
            else:
                result = dict(example["result"])
                if result.get("status") == "error":
                    ReadingsErrorContract.model_validate(result)
                elif name == "get_lectionary":
                    assert result.pop("status") == "success"
                    LectionaryResultContract.model_validate(result)
                elif result.get("source") == "lectionary":
                    RitualReadingsResultContract.model_validate(result)
                else:
                    DailyMassResultContract.model_validate(result)
