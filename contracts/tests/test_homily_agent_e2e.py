"""Independent live checks of the Homily Agent A2A 1.0 boundary."""

from copy import deepcopy

import httpx
import pytest

from conftest import MOCK_LITURGICAL_DATA, a2a_post
from test_liturgy_contract import extract_reply, request_payload
from models import HomilySuccessContract


def homily_call(url, operation, params):
    response = a2a_post(url.rstrip("/") + "/", headers={"A2A-Version": "1.0"},
                        json=request_payload(operation, params), timeout=120.0)
    assert response.status_code == 200
    return extract_reply(response.json())


def test_health(homily_url):
    response = httpx.get(homily_url + "/health")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "agent": "homily_agent"}


class TestHomilyAgentGenerate:
    @pytest.mark.parametrize("occasion", ["mass", "marriage", "baptism", "funeral"])
    def test_generate_homily_occasions(self, homily_url, occasion):
        data = deepcopy(MOCK_LITURGICAL_DATA)
        data["occasion"] = data["metadata"]["occasion"] = occasion
        result = HomilySuccessContract.model_validate(homily_call(homily_url, "generate", {
            "liturgical_data": data, "occasion": occasion,
            "preferences": {"target_word_count": 200, "tone": "conversational"},
        }))
        assert result.data.homily.occasion == occasion
        assert result.data.homily.liturgical_date == data["date"]
        assert len(result.data.homily.introduction.content) > 20

    def test_generate_homily_missing_data(self, homily_url):
        assert homily_call(homily_url, "generate", {"occasion": "mass"}) == {
            "status": "error", "error": "invalid_request",
        }


@pytest.mark.parametrize("operation", ["refine", "adjust_tone"])
def test_full_draft_revision(homily_url, operation):
    result = HomilySuccessContract.model_validate(homily_call(homily_url, operation, {
        "liturgical_data": MOCK_LITURGICAL_DATA, "occasion": "mass",
        "existing_draft": "Full existing draft for the fixture.",
        "preferences": {"target_word_count": 200, "tone": "celebratory"},
    }))
    assert result.data.homily.liturgical_date == MOCK_LITURGICAL_DATA["date"]


class TestHomilyAgentErrors:
    @pytest.mark.parametrize("data_occasion", ["mass", "marriage"])
    def test_explicit_occasion_conflict(self, homily_url, data_occasion):
        data = deepcopy(MOCK_LITURGICAL_DATA)
        data["occasion"] = data_occasion
        assert homily_call(homily_url, "generate", {"occasion": "marriage", "liturgical_data": data}) == {
            "status": "error", "error": "invalid_request",
        }

    @pytest.mark.parametrize("count", [True, 200.5, 49, 3001])
    def test_bad_word_count(self, homily_url, count):
        assert homily_call(homily_url, "generate", {
            "liturgical_data": MOCK_LITURGICAL_DATA, "preferences": {"target_word_count": count},
        }) == {"status": "error", "error": "invalid_request"}

    def test_incomplete_sunday_rejected(self, homily_url):
        data = deepcopy(MOCK_LITURGICAL_DATA)
        data["date"] = data["metadata"]["date"] = "2026-10-11"
        assert homily_call(homily_url, "generate", {"liturgical_data": data}) == {
            "status": "error", "error": "invalid_request",
        }

    def test_unknown_operation(self, homily_url):
        assert homily_call(homily_url, "unknown", {}) == {
            "status": "error", "error": "invalid_request",
        }
