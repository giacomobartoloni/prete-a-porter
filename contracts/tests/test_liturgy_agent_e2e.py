"""Independent live checks for the Liturgy Agent A2A 1.0 boundary."""

import pytest
import httpx

from test_liturgy_contract import liturgy_call


def test_health(liturgy_url):
    result = httpx.get(liturgy_url + "/health")
    assert result.status_code == 200
    assert result.json() == {"status": "healthy", "agent": "liturgy_agent"}


class TestLiturgyAgentGetReadings:
    def test_get_readings_mass(self, liturgy_url):
        result = liturgy_call(liturgy_url, "get_readings", {"occasion": "mass"})
        assert result["status"] == "success"
        data = result["data"]
        assert "date" in data
        assert "season" in data["metadata"]
        assert "color" in data["metadata"]
        for key in ("first_reading", "psalm", "gospel"):
            assert data[key]["reference"].strip()
            assert data[key]["text"].strip()

    def test_get_readings_specific_date(self, liturgy_url):
        result = liturgy_call(liturgy_url, "get_readings", {"occasion": "mass", "date": "2026-04-05"})
        assert result["status"] == "success"
        assert result["data"]["date"] == "2026-04-05"

    @pytest.mark.parametrize("params", [
        {"occasion": "invalid_occasion"}, {}, {"occasion": "mass", "date": "not-a-date"},
        {"occasion": "mass", "date": "2026-02-30"}, {"occasion": 123},
    ])
    def test_invalid_readings(self, liturgy_url, params):
        assert liturgy_call(liturgy_url, "get_readings", params) == {
            "status": "error", "error": "invalid_request",
        }


class TestLiturgyAgentGetLectionary:
    @pytest.mark.parametrize("occasion", ["marriage", "baptism", "funeral"])
    def test_get_lectionary(self, liturgy_url, occasion):
        result = liturgy_call(liturgy_url, "get_lectionary", {"occasion": occasion})
        assert result["status"] == "success"
        assert result["occasion"] == occasion
        assert result["readings_count"] > 0


class TestLiturgyAgentCache:
    def test_cache_hit(self, liturgy_url):
        params = {"occasion": "mass", "date": "2026-06-01"}
        assert liturgy_call(liturgy_url, "get_readings", params)["status"] == "success"
        result = liturgy_call(liturgy_url, "get_readings", params)
        assert result["status"] == "success"
        assert result["source"] == "cache"
