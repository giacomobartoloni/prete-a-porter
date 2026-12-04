"""Exercise the actual provider-free Liturgy A2A handler."""

from unittest.mock import AsyncMock

import pytest

from liturgy_agent.main import LiturgyAgentHandler


@pytest.fixture
def handler(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "liturgy.db"))
    monkeypatch.delenv("TEST_MODE", raising=False)
    for name in ("ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    def unexpected_model(*args, **kwargs):
        pytest.fail("Liturgy must not initialize an LLM")

    monkeypatch.setattr("prete_agent_support.create_llm", unexpected_model)
    return LiturgyAgentHandler()


@pytest.mark.asyncio
async def test_daily_aliases_use_one_validated_retrieval_and_cache(handler, monkeypatch):
    day = "2026-12-06"
    readings = {
        key: {"reference": ref, "text": f"Fixture text for {key}"}
        for key, ref in (
            ("first_reading", "Is 40,1-5.9-11"),
            ("psalm", "Sal 84"),
            ("second_reading", "2 Pt 3,8-14"),
            ("gospel", "Mc 1,1-8"),
        )
    }
    fetch = AsyncMock(return_value={
        "date": day,
        "sources": {"evangelizo.ws": {"liturgic_title": "Avvento", **readings}},
    })
    monkeypatch.setattr("liturgy_agent.agent.fetch_liturgical_data", fetch)
    for index, occasion in enumerate(("mass", "sunday", "weekday", "daily")):
        result = await handler("get_readings", {"date": day, "occasion": occasion})
        assert result["status"] == "success"
        assert result["source"] == ("web" if index == 0 else "cache")
        assert result["data"]["date"] == day
        assert result["data"]["occasion"] == "mass"
        assert isinstance(result["data"]["cached_at"], str)
        for key, reading in readings.items():
            assert result["data"][key]["text"] == reading["text"]
    fetch.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("occasion", ["marriage", "baptism", "funeral"])
async def test_ritual_operations_use_packaged_data_without_a_model(handler, occasion):
    result = await handler("get_readings", {"occasion": occasion})
    lectionary = await handler("get_lectionary", {"occasion": occasion})
    assert result["status"] == "success"
    assert result["source"] == "lectionary"
    assert lectionary["occasion"] == occasion
    assert lectionary["lectionary"] == result["data"]
    assert lectionary["readings_count"] > 0
