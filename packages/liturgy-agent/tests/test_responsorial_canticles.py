"""Regression coverage for Evangelizo's responsorial canticle classification.

The 2026-12-13 fixture reproduces owner-observed metadata; body texts are
synthetic placeholders, not a verbatim copy of the upstream readings.
"""

from copy import deepcopy
from datetime import datetime

import pytest

from liturgy_agent.agent import LiturgyAgent
from liturgy_agent.scrapers import EvangelizeScraper, ScraperError


@pytest.fixture
def readings():
    return [
        {
            "book_type": "reading",
            "reading_code": "Is 61,1-2a#Is 61,10-11",
            "reference_displayed": "61,1-2a.10-11.",
            "book": {"code": "Is", "full_title": "Libro di Isaia"},
            "title": "Libro di Isaia",
            "chorus": None,
            "text": "First reading fixture",
        },
        {
            "book_type": "gospel",
            "reading_code": "Lc 1,46-48#Lc 1,49-50#Lc 1,53-54",
            "reference_displayed": "1,46-48.49-50.53-54.",
            "book": {"code": "Lc", "full_title": "Dal Vangelo di Gesù Cristo secondo Luca"},
            "title": "Dal Vangelo di Gesù Cristo secondo Luca",
            "chorus": "R. La mia anima esulta nel mio Dio.",
            "text": "Responsorial canticle fixture",
        },
        {
            "book_type": "reading",
            "reading_code": "1_Th 5,16-24",
            "reference_displayed": "5,16-24.",
            "book": {"code": "1_Th", "full_title": "Prima lettera ai Tessalonicesi"},
            "title": "Prima lettera ai Tessalonicesi",
            "chorus": None,
            "text": "Second reading fixture",
        },
        {
            "book_type": "gospel",
            "reading_code": "Jn 1,6-8#Jn 1,19-28",
            "reference_displayed": "1,6-8.19-28.",
            "book": {"code": "Jn", "full_title": "Dal Vangelo di Gesù Cristo secondo Giovanni"},
            "title": "Dal Vangelo di Gesù Cristo secondo Giovanni",
            "chorus": None,
            "text": "Gospel fixture",
        },
    ]


def _parse(readings, day="2026-12-13"):
    return EvangelizeScraper.__new__(EvangelizeScraper)._parse_daily_gospel_api(
        {"data": {"readings": readings}}, day
    )


@pytest.mark.parametrize("canticle_type", ["gospel", "reading", "psalm"])
def test_responsorial_role_is_distinct_from_book_type(readings, canticle_type):
    readings[1]["book_type"] = canticle_type
    result = _parse(readings)
    assert result["first_reading"]["reading_code"] == readings[0]["reading_code"]
    assert result["psalm"]["reading_code"] == readings[1]["reading_code"]
    assert result["psalm"]["chorus"] == readings[1]["chorus"]
    assert result["second_reading"]["reading_code"] == readings[2]["reading_code"]
    assert result["gospel"]["reading_code"] == readings[3]["reading_code"]
    assert result["gospel_reference"] == result["gospel"]["reference"]
    assert result["gospel_text"] == readings[3]["text"]


def test_sunday_canticle_builds_complete_mass(readings, tmp_path):
    result = _parse(readings)
    agent = LiturgyAgent(cache_db_path=str(tmp_path / "cache.db"))
    mass = agent._build_reading_from_scraped(
        {"date": "2026-12-13", "sources": {"evangelizo.ws": result}},
        datetime(2026, 12, 13),
    )
    assert mass.psalm.text == readings[1]["text"]
    assert mass.psalm.type == "Psalm"
    assert mass.psalm.reference == result["psalm"]["reference"]
    assert mass.gospel.type == "Gospel"
    assert mass.second_reading.text == readings[2]["text"]
    assert mass.gospel.text == readings[3]["text"]


@pytest.mark.parametrize("chorus", [None, "", "   ", 7, {"text": "R."}])
def test_missing_or_invalid_chorus_cannot_identify_canticle(readings, chorus):
    readings[1]["chorus"] = chorus
    with pytest.raises(ScraperError, match="No psalm reading"):
        _parse(readings)


def test_multiple_chorus_candidates_are_rejected(readings):
    readings[2]["chorus"] = "Another refrain"
    with pytest.raises(ScraperError, match="Ambiguous responsorial canticle"):
        _parse(readings)


def test_canticle_cannot_replace_missing_gospel(readings):
    with pytest.raises(ScraperError, match="Ambiguous responsorial canticle"):
        _parse(readings[:-1])


def test_multiple_remaining_gospels_are_rejected(readings):
    readings.append(deepcopy(readings[-1]))
    with pytest.raises(ScraperError, match="Ambiguous responsorial canticle"):
        _parse(readings)


def test_canticle_after_gospel_is_rejected(readings):
    readings[1], readings[-1] = readings[-1], readings[1]
    with pytest.raises(ScraperError, match="Ambiguous responsorial canticle"):
        _parse(readings)


def test_canticle_without_preceding_reading_is_rejected(readings):
    with pytest.raises(ScraperError, match="Ambiguous responsorial canticle"):
        _parse(readings[1:])


def test_blank_canticle_text_is_rejected(readings):
    readings[1]["text"] = " "
    with pytest.raises(ScraperError, match="blank psalm"):
        _parse(readings)


def test_weekday_canticle_without_second_reading(readings):
    readings.pop(2)
    result = _parse(readings, day="2026-12-14")
    assert "second_reading" not in result
    assert result["psalm"]["text"] == readings[1]["text"]
    assert result["gospel"]["text"] == readings[-1]["text"]


def test_canticle_after_two_plain_readings_is_rejected(readings):
    readings[1], readings[2] = readings[2], readings[1]
    with pytest.raises(ScraperError, match="Ambiguous responsorial canticle"):
        _parse(readings)
