"""
Multi-step user scenario end-to-end tests.
"""

import pytest
from copy import deepcopy

from conftest import MOCK_LITURGICAL_DATA
from test_homily_agent_e2e import homily_call
from test_liturgy_contract import liturgy_call


class TestFullFlow:
    def test_readings_then_homily(self, liturgy_url, homily_url):
        """Full flow: get readings from liturgy agent, then generate homily."""
        result = liturgy_call(liturgy_url, "get_readings", {"occasion": "mass"})
        assert result["status"] == "success"
        readings = result["data"]

        homily_result = homily_call(homily_url, "generate", {
            "liturgical_data": readings,
            "occasion": "mass",
            "preferences": {"tone": "conversational", "length": "medium"},
        })
        assert homily_result["status"] == "success"
        homily = homily_result["data"]["homily"]
        assert homily["introduction"]["content"] is not None

    def test_wedding_flow(self, liturgy_url, homily_url):
        """Wedding flow: lectionary → homily generation."""
        lectionary_result = liturgy_call(liturgy_url, "get_lectionary", {"occasion": "marriage"})
        assert "lectionary" in lectionary_result

        readings = deepcopy(MOCK_LITURGICAL_DATA)
        readings["occasion"] = readings["metadata"]["occasion"] = "marriage"
        homily_result = homily_call(homily_url, "generate", {
            "liturgical_data": readings,
            "occasion": "marriage",
            "preferences": {"tone": "celebratory"},
        })
        assert homily_result["status"] == "success"

    def test_error_recovery(self, liturgy_url):
        """Error on bad request, then success on corrected request."""
        assert liturgy_call(liturgy_url, "get_readings", {}) == {
            "status": "error", "error": "invalid_request",
        }
        result = liturgy_call(liturgy_url, "get_readings", {"occasion": "mass"})
        assert result["status"] == "success"
