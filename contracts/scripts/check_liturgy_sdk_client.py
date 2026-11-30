"""Check the real orchestrator SDK client against the running fixture service."""

import asyncio

from chat_orchestrator.tools import get_lectionary_options, request_liturgical_data


async def main():
    sunday = await request_liturgical_data("mass", "2026-10-11")
    assert sunday["status"] == "success", sunday
    assert sunday["data"]["date"] == "2026-10-11"
    assert sunday["data"]["second_reading"]["reference"].strip()
    assert sunday["data"]["second_reading"]["text"].strip()

    ritual = await request_liturgical_data("marriage")
    assert ritual["status"] == "success" and ritual["source"] == "lectionary"
    readings = ritual["data"]["marriage"]["general_readings"]
    assert readings and all(type(r["id"]) is int for r in readings)

    lectionary = await get_lectionary_options("marriage")
    assert "status" not in lectionary
    assert type(lectionary["readings_count"]) is int
    assert lectionary["readings_count"] == len(readings)

    invalid = await request_liturgical_data("mass", "not-a-date")
    assert invalid == {"status": "error", "error": "invalid_request"}
    print("PASS real orchestrator SDK client: Sunday readings, ritual, lectionary, rejection")


if __name__ == "__main__":
    asyncio.run(main())
