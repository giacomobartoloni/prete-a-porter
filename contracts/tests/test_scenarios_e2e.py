"""
Multi-step user scenario end-to-end tests.
"""

import pytest
from copy import deepcopy

from conftest import MOCK_LITURGICAL_DATA, a2a_post
from test_liturgy_contract import liturgy_call


class TestFullFlow:
    def test_readings_then_homily(self, liturgy_url, homily_url):
        """Full flow: get readings from liturgy agent, then generate homily."""
        result = liturgy_call(liturgy_url, "get_readings", {"occasion": "mass"})
        assert result["status"] == "success"
        readings = result["data"]

        resp = a2a_post(homily_url + "/", json={
            "jsonrpc": "2.0", "id": "2", "method": "homily.generate",
            "params": {
                "liturgical_data": readings,
                "occasion": "mass",
                "preferences": {"tone": "conversational", "length": "medium"},
            },
        }, timeout=120.0)
        assert resp.status_code == 200
        homily_result = resp.json()["result"]
        assert homily_result["status"] == "success"
        homily = homily_result["data"]["homily"]
        assert homily["introduction"]["content"] is not None

    def test_wedding_flow(self, liturgy_url, homily_url):
        """Wedding flow: lectionary → homily generation."""
        lectionary_result = liturgy_call(liturgy_url, "get_lectionary", {"occasion": "marriage"})
        assert "lectionary" in lectionary_result

        readings = deepcopy(MOCK_LITURGICAL_DATA)
        readings["occasion"] = readings["metadata"]["occasion"] = "marriage"
        resp = a2a_post(homily_url + "/", json={
            "jsonrpc": "2.0", "id": "2", "method": "homily.generate",
            "params": {
                "liturgical_data": readings,
                "occasion": "marriage",
                "preferences": {"tone": "celebratory"},
            },
        }, timeout=120.0)
        assert resp.status_code == 200
        assert resp.json()["result"]["status"] == "success"

    def test_error_recovery(self, liturgy_url):
        """Error on bad request, then success on corrected request."""
        assert liturgy_call(liturgy_url, "get_readings", {}) == {
            "status": "error", "error": "invalid_request",
        }
        result = liturgy_call(liturgy_url, "get_readings", {"occasion": "mass"})
        assert result["status"] == "success"
