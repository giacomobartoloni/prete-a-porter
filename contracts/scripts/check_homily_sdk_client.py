"""Exercise the actual supervisor SDK client against both running services."""

import asyncio

from chat_orchestrator.tools import request_homily_generation, request_homily_refinement, request_liturgical_data


async def main():
    readings = await request_liturgical_data("mass", "2026-10-11")
    assert readings["status"] == "success", readings
    preferences = {"target_word_count": 200, "target_audience": "youth"}
    generated = await request_homily_generation(readings, "mass", preferences)
    assert generated["status"] == "success", generated
    homily = generated["data"]["homily"]
    keys = ("introduction", "reading_reflection", "practical_application", "conclusion")
    assert homily["liturgical_date"] == "2026-10-11"
    assert sum(len(homily[k]["content"].split()) for k in keys) == 200
    draft = "\n".join(homily[k]["content"] for k in keys)
    revised = await request_homily_refinement(readings, "mass",
        {"target_word_count": 300, "tone": "conversational"}, draft)
    assert revised["status"] == "success", revised
    homily = revised["data"]["homily"]
    assert homily["liturgical_date"] == "2026-10-11"
    assert sum(len(homily[k]["content"].split()) for k in keys) == 300
    print("PASS real orchestrator SDK client: Homily generation and full-draft revision")


if __name__ == "__main__":
    asyncio.run(main())
