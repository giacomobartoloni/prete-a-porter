"""Precise authoring constraints cross the existing A2A boundary unchanged."""


import pytest

from chat_core import tools


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["generate", "refine"])
async def test_word_count_and_revision_constraints_reach_specialist_without_retries(monkeypatch, operation):
    from chat_core import remote_agents

    observed = []

    async def client(url, payload, *, timeout):
        observed.append((url, payload, timeout))
        return {"status": "success", "data": {"homily": "specialist output"}}

    monkeypatch.setattr(remote_agents, "request_homily", client)

    async def full(mapped, occasion):
        return mapped

    monkeypatch.setattr(tools, "_with_full_reading_texts", full)
    data = {
        "date": "2026-11-01",
        "occasion": "mass",
        "metadata": {"sunday_or_weekday": "Weekday"},
        "first_reading": {"reference": "Ap 7", "text": "prima"},
        "psalm": {"reference": "Sal 23", "text": "salmo"},
        "gospel": {"reference": "Mt 5", "text": "beati gli operatori di pace"},
    }
    prefs = {"target_word_count": 200, "instructions": "Riscrivi con una lite tra fratelli", "target_audience": "youth", "parables": ["Figlio prodigo (Lc 15,11-32)"], "themes": ["CCC §263"]}
    references = [{"source": "CCC", "locator": {"paragraph": 263}}]
    if operation == "generate":
        result = await tools.request_homily_generation(data, "mass", prefs, references=references)
    else:
        result = await tools.request_homily_refinement(
            data, "mass", prefs, "Bozza integrale", references=references
        )
    assert result["status"] == "success"
    assert len(observed) == 1
    url, payload, timeout = observed[0]
    assert url.endswith(":8002")
    assert payload["operation"] == operation
    assert payload["preferences"] == prefs
    assert payload["references"] == references
    if operation == "refine":
        assert payload["existing_draft"] == "Bozza integrale"
    else:
        assert "existing_draft" not in payload
    assert timeout == 110


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_data", [None, "[]", "null", "not-json", {"date": "2025-11-01"}])
async def test_refinement_keeps_authoritative_date_even_if_model_changes_year(monkeypatch, invalid_data):
    import json

    from langchain_core.messages import AIMessage

    from chat_core import graph

    observed = []

    class Tool:
        async def ainvoke(self, args):
            observed.append(args)
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "refine_homily", Tool())
    state = {
        "messages": [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "refine",
                        "name": "refine_homily",
                        "args": {
                            "liturgical_data": json.dumps({"date": "2025-11-01", "gospel": {"text": "wrong year"}}),
                            "occasion": "mass",
                            "existing_draft": "original",
                        },
                    }
                ],
            )
        ],
        "liturgical_context": {"date": "2026-11-01", "occasion": "mass"},
    }
    if invalid_data is not None:
        state["messages"][0].tool_calls[0]["args"]["liturgical_data"] = invalid_data
    await graph.tools_node(state)
    data = json.loads(observed[0]["liturgical_data"])
    assert data == {"date": "2026-11-01", "occasion": "mass"}
    assert observed[0]["existing_draft"] == "original"


@pytest.mark.asyncio
async def test_new_generation_updates_context_before_refinement_in_same_turn(monkeypatch):
    import json

    from langchain_core.messages import AIMessage

    from chat_core import graph

    seen = []

    class Generation:
        async def ainvoke(self, args):
            return {"status": "success", "data": {"homily": {"liturgical_date": "2026-12-25", "occasion": "mass"}}}

    class Refinement:
        async def ainvoke(self, args):
            seen.append(args)
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    monkeypatch.setitem(graph.TOOLS_REGISTRY, "refine_homily", Refinement())
    state = {
        "messages": [
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "new", "name": "generate_homily", "args": {}},
                    {
                        "id": "edit",
                        "name": "refine_homily",
                        "args": {"liturgical_data": json.dumps({"date": "2026-11-01"}), "occasion": "mass"},
                    },
                ],
            )
        ],
        "liturgical_context": {"date": "2026-11-01", "occasion": "mass"},
    }
    result = await graph.tools_node(state)
    assert json.loads(seen[0]["liturgical_data"])["date"] == "2026-12-25"
    assert result["liturgical_context"]["date"] == "2026-12-25"


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        {"date": "bad", "occasion": "mass"},
        {"date": None, "occasion": "mass"},
        [],
        {"date": "2026-11-01", "occasion": "invalid"},
        {"date": "2026-11-01", "occasion": []},
        {"date": "2026-11-01", "occasion": {}},
    ],
)
def test_invalid_adapter_context_is_ignored(value):
    from chat_core.context import parse_liturgical_context

    assert parse_liturgical_context(value) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes,ui,expected",
    [
        (None, {}, "youth"),
        ('{"target_audience":"adults"}', {}, "adults"),
        (None, {"target_audience": "adults"}, "adults"),
    ],
)
async def test_refinement_inherits_audience_unless_explicitly_changed(monkeypatch, changes, ui, expected):
    from langchain_core.messages import AIMessage

    from chat_core import graph, tools

    observed = []

    async def refine(data, occasion, preferences, existing_draft):
        observed.append(preferences)
        return {"status": "success", "data": {"homily": {"liturgical_date": "2026-11-01", "occasion": "mass"}}}

    monkeypatch.setattr(tools, "request_homily_refinement", refine)
    args = {
        "liturgical_data": "{}",
        "occasion": "mass",
        "preferences": '{"target_audience":"adults","target_word_count":200}',
        "existing_draft": "draft",
    }
    if changes:
        args["preference_changes"] = changes
    state = {
        "messages": [AIMessage(content="", tool_calls=[{"id": "edit", "name": "refine_homily", "args": args}])],
        "liturgical_context": {
            "date": "2026-11-01",
            "occasion": "mass",
            "preferences": {"target_audience": "youth", "tone": "formal"},
        },
        "preference_overrides": ui,
    }
    result = await graph.tools_node(state)
    assert observed[0]["target_audience"] == expected
    assert observed[0]["target_word_count"] == 200
    assert observed[0]["tone"] == "formal"
    assert result["liturgical_context"]["preferences"]["target_audience"] == expected


def test_context_keeps_valid_stable_preferences_only():
    from chat_core.context import parse_liturgical_context

    context = parse_liturgical_context(
        {
            "date": "2026-11-01",
            "occasion": "mass",
            "preferences": {
                "target_audience": "youth",
                "tone": "formal",
                "instructions": "old school",
                "target_word_count": 500,
            },
        }
    )
    assert context["preferences"] == {"target_audience": "youth", "tone": "formal", "target_word_count": 500}


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["not json", "{'target_word_count': 200}"])
async def test_recoverable_preference_strings_cannot_bypass_profile_pin(monkeypatch, raw):
    from langchain_core.messages import AIMessage

    from chat_core import graph, tools

    seen = []

    async def refine(data, occasion, preferences, existing_draft):
        seen.append(preferences)
        return {"status": "success"}

    monkeypatch.setattr(tools, "request_homily_refinement", refine)
    state = {
        "messages": [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "edit",
                        "name": "refine_homily",
                        "args": {
                            "liturgical_data": "{}",
                            "occasion": "mass",
                            "existing_draft": "draft",
                            "preferences": raw,
                        },
                    }
                ],
            )
        ],
        "liturgical_context": {"date": "2026-11-01", "occasion": "mass", "preferences": {"target_audience": "youth"}},
    }
    await graph.tools_node(state)
    assert seen[0]["target_audience"] == "youth"
    if raw.startswith("{"):
        assert seen[0]["target_word_count"] == 200


@pytest.mark.asyncio
async def test_explicit_change_removes_obsolete_ui_override_in_same_turn(monkeypatch):
    import json

    from langchain_core.messages import AIMessage

    from chat_core import graph, tools

    seen = []

    async def refine(data, occasion, preferences, existing_draft):
        seen.append(preferences["target_audience"])
        return {"status": "success", "data": {"homily": {"liturgical_date": "2026-11-01", "occasion": "mass"}}}

    monkeypatch.setattr(tools, "request_homily_refinement", refine)
    calls = [
        {
            "id": str(i),
            "name": "refine_homily",
            "args": {
                "liturgical_data": "{}",
                "occasion": "mass",
                "existing_draft": "draft",
                "preferences": json.dumps({"target_audience": "youth", "target_word_count": 200}),
                **({"preference_changes": '{"target_audience":"adults"}'} if i == 0 else {}),
            },
        }
        for i in range(2)
    ]
    state = {
        "messages": [AIMessage(content="", tool_calls=calls)],
        "liturgical_context": {"date": "2026-11-01", "occasion": "mass", "preferences": {"target_audience": "youth"}},
        "preference_overrides": {"target_audience": "youth"},
    }
    result = await graph.tools_node(state)
    assert seen == ["adults", "adults"]
    assert result["preference_overrides"] == {}


@pytest.mark.asyncio
async def test_failed_refinement_never_changes_profile_or_ui_overrides(monkeypatch):
    from langchain_core.messages import AIMessage

    from chat_core import graph, tools

    async def fail(*args):
        return {"error": "Model unavailable"}

    monkeypatch.setattr(tools, "request_homily_refinement", fail)
    context = {"date": "2026-11-01", "occasion": "mass", "preferences": {"target_audience": "youth"}}
    state = {
        "messages": [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "edit",
                        "name": "refine_homily",
                        "args": {
                            "liturgical_data": "{}",
                            "occasion": "mass",
                            "existing_draft": "draft",
                            "preference_changes": '{"target_audience":"adults"}',
                        },
                    }
                ],
            )
        ],
        "liturgical_context": context,
        "preference_overrides": {"target_audience": "youth"},
    }
    result = await graph.tools_node(state)
    assert result["liturgical_context"] == context
    assert result["preference_overrides"] == {"target_audience": "youth"}


def _full_reading_context(day: str, gospel: str) -> dict:
    data = {
        "date": day,
        "occasion": "mass",
        "metadata": {
            "date": day,
            "occasion": "mass",
            "season": "Advent",
            "color": "Purple",
            "year_cycle": "B",
            "sunday_or_weekday": "Sunday",
        },
        "first_reading": {"reference": "Is 40", "text": "prima lettura", "type": "First"},
        "psalm": {"reference": "Sal 85", "text": "salmo", "type": "Psalm"},
        "second_reading": {"reference": "2 Pt 3", "text": "seconda lettura", "type": "Second"},
        "gospel": {"reference": "Mc 1", "text": gospel, "type": "Gospel"},
    }
    return {"date": day, "occasion": "mass", "liturgical_data": data, "readings_source": "liturgy"}


def _freeze_today(monkeypatch, value: str = "2026-12-03") -> None:
    from datetime import datetime

    from chat_core import graph

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(f"{value}T12:00:00")

    monkeypatch.setattr(graph, "datetime", FrozenDateTime)
    monkeypatch.setattr(tools, "datetime", FrozenDateTime)


@pytest.mark.asyncio
async def test_generation_reuses_selected_readings_before_liturgy_call(monkeypatch):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    selected = _full_reading_context("2026-12-06", "Vangelo di domenica prossima")
    today = tools._today_iso()
    reading_calls = []
    homily_calls = []

    class Readings:
        async def ainvoke(self, args):
            reading_calls.append(args)
            return {"status": "success", "date": today, "occasion": "mass", "data": {}}

    class Generation:
        async def ainvoke(self, args):
            homily_calls.append(args)
            return {
                "status": "success",
                "data": {"homily": {"liturgical_date": "2026-12-06", "occasion": "mass"}},
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    state = {
        "messages": [
            HumanMessage(content="Prepara un'omelia per bambini"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "read",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "sunday", "date": today},
                    },
                    {
                        "id": "generate",
                        "name": "generate_homily",
                        "args": {
                            "liturgical_data": json.dumps({"date": today, "gospel": {"text": "wrong"}}),
                            "occasion": "mass",
                        },
                    },
                ],
            ),
        ],
        "liturgical_context": selected,
    }

    result = await graph.tools_node(state)

    assert reading_calls == []
    assert json.loads(homily_calls[0]["liturgical_data"]) == selected["liturgical_data"]
    assert result["liturgical_context"]["date"] == "2026-12-06"
    assert result["homily_context"]["date"] == "2026-12-06"


@pytest.mark.asyncio
async def test_explicit_natural_date_wins_over_relative_calculation(monkeypatch):
    import json

    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    old = _full_reading_context("2026-12-06", "Vangelo precedente")
    fresh = _full_reading_context("2026-12-13", "Vangelo del 13 dicembre")
    reading_calls = []
    homily_calls = []

    class Readings:
        async def ainvoke(self, args):
            reading_calls.append(args)
            if args["date"] == "2026-12-20":
                return {"status": "error", "date": args["date"]}
            return {"status": "success", "date": "2026-12-13", "occasion": "mass", "data": fresh["liturgical_data"]}

    class Generation:
        async def ainvoke(self, args):
            homily_calls.append(args)
            return {
                "status": "success",
                "data": {"homily": {"liturgical_date": "2026-12-13", "occasion": "mass"}},
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    state = {
        "messages": [
            HumanMessage(content="Prepara l'omelia per domenica 13 dicembre"),
            AIMessage(
                content="",
                tool_calls=[{"id": "date", "name": "calculate_date", "args": {"query": "next Sunday"}}],
            ),
            ToolMessage(content="Sunday, December 06, 2026", tool_call_id="date", name="calculate_date"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "failed-read",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "sunday", "date": "2026-12-20"},
                    },
                    {"id": "read", "name": "get_liturgical_readings", "args": {"occasion": "sunday", "date": "2026-12-13"}},
                    {
                        "id": "generate",
                        "name": "generate_homily",
                        "args": {"liturgical_data": json.dumps(fresh["liturgical_data"]), "occasion": "mass"},
                    },
                ],
            ),
        ],
        "liturgical_context": old,
        "homily_context": old,
    }

    result = await graph.tools_node(state)

    assert reading_calls == [{"occasion": "sunday", "date": "2026-12-13"}]
    assert json.loads(homily_calls[0]["liturgical_data"]) == fresh["liturgical_data"]
    assert result["liturgical_context"]["date"] == "2026-12-13"
    assert result["homily_context"]["date"] == "2026-12-13"


@pytest.mark.asyncio
async def test_multiple_explicit_reading_dates_are_matched_to_their_own_context(monkeypatch):
    import ast

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    selected = _full_reading_context("2026-12-06", "Vangelo del 6 dicembre")
    today = tools._today_iso()
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            fresh = _full_reading_context(args["date"], f"Vangelo del {args['date']}")
            return {
                "status": "success",
                "date": args["date"],
                "occasion": "mass",
                "data": fresh["liturgical_data"],
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Confronta le letture del 2026-11-29 e del 2026-12-06"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "november",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": "2026-11-29"},
                    },
                    {
                        "id": "december",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": "2026-12-06"},
                    },
                ],
            ),
        ],
        "liturgical_context": selected,
    }

    result = await graph.tools_node(state)

    assert calls == [{"occasion": "mass", "date": "2026-11-29"}]
    reading_results = [ast.literal_eval(message.content) for message in result["messages"]]
    assert [reading["date"] for reading in reading_results] == ["2026-11-29", "2026-12-06"]


@pytest.mark.asyncio
async def test_comparison_across_tool_rounds_fetches_each_requested_date(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    selected = _full_reading_context("2026-12-06", "Vangelo del 6 dicembre")
    today = tools._today_iso()
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            fresh = _full_reading_context(args["date"], f"Vangelo del {args['date']}")
            return {
                "status": "success",
                "date": args["date"],
                "occasion": "mass",
                "data": fresh["liturgical_data"],
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    user = HumanMessage(content="Confronta prima e seconda domenica di Avvento")
    first_call = AIMessage(
        content="",
        tool_calls=[
            {
                "id": "first",
                "name": "get_liturgical_readings",
                "args": {"occasion": "mass", "date": "2026-11-29"},
            }
        ],
    )
    first = await graph.tools_node({"messages": [user, first_call], "liturgical_context": selected})
    first_result = ToolMessage(
        content=first["messages"][0].content,
        tool_call_id="first",
        name="get_liturgical_readings",
    )
    second_call = AIMessage(
        content="",
        tool_calls=[
            {
                "id": "second",
                "name": "get_liturgical_readings",
                "args": {"occasion": "mass", "date": "2026-12-06"},
            }
        ],
    )

    await graph.tools_node(
        {
            "messages": [user, first_call, first_result, second_call],
            **{key: value for key, value in first.items() if key != "messages"},
        }
    )

    assert [call["date"] for call in calls] == ["2026-11-29", "2026-12-06"]


@pytest.mark.asyncio
@pytest.mark.parametrize("date_succeeded", [False, True])
async def test_unrelated_or_failed_date_resolution_does_not_replace_selected_readings(monkeypatch, date_succeeded):
    from datetime import date

    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from chat_core import graph

    selected = _full_reading_context("2026-12-06", "Vangelo del 6 dicembre")
    today = tools._today_iso()
    today_text = date.fromisoformat(today).strftime("%A, %B %d, %Y")
    date_output = today_text if date_succeeded else f"Could not parse date query: 'today'. Today is {today_text}."
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "error", "date": args.get("date")}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Perché non hai potuto preparare l'omelia?"),
            AIMessage(
                content="",
                tool_calls=[{"id": "date", "name": "calculate_date", "args": {"query": "today"}}],
            ),
            ToolMessage(content=date_output, tool_call_id="date", name="calculate_date"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "read",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": today},
                    }
                ],
            ),
        ],
        "liturgical_context": selected,
    }

    result = await graph.tools_node(state)

    assert calls == []
    assert result["liturgical_context"]["date"] == "2026-12-06"


@pytest.mark.asyncio
async def test_generation_does_not_replace_requested_ritual_readings_with_mass_context(monkeypatch):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    mass = _full_reading_context("2026-12-06", "Vangelo della domenica")
    ritual_data = {
        "date": "2026-12-12",
        "occasion": "marriage",
        "first_reading": {"reference": "Tb 8", "text": "lettura scelta", "type": "First"},
        "psalm": {"reference": "Sal 128", "text": "salmo scelto", "type": "Psalm"},
        "gospel": {"reference": "Mt 19", "text": "vangelo scelto", "type": "Gospel"},
    }
    observed = []

    class Generation:
        async def ainvoke(self, args):
            observed.append(args)
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    state = {
        "messages": [
            HumanMessage(content="Prepara un'omelia per un matrimonio"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "generate",
                        "name": "generate_homily",
                        "args": {"liturgical_data": json.dumps(ritual_data), "occasion": "marriage"},
                    }
                ],
            ),
        ],
        "liturgical_context": mass,
    }

    await graph.tools_node(state)

    assert observed[0]["occasion"] == "marriage"
    assert json.loads(observed[0]["liturgical_data"]) == ritual_data


@pytest.mark.asyncio
async def test_refinement_stays_with_its_draft_after_a_ritual_selection(monkeypatch):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    draft = _full_reading_context("2026-12-06", "Vangelo della bozza")
    observed = []

    class Refinement:
        async def ainvoke(self, args):
            observed.append(args)
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "refine_homily", Refinement())
    state = {
        "messages": [
            HumanMessage(content="Rivedi l'omelia precedente"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "refine",
                        "name": "refine_homily",
                        "args": {
                            "liturgical_data": json.dumps({"date": "2026-12-12", "occasion": "marriage"}),
                            "occasion": "marriage",
                            "existing_draft": "Omelia della Messa del 6 dicembre",
                        },
                    }
                ],
            ),
        ],
        "liturgical_context": {"date": "2026-12-12", "occasion": "marriage"},
        "homily_context": draft,
    }

    await graph.tools_node(state)

    assert observed[0]["occasion"] == "mass"
    assert json.loads(observed[0]["liturgical_data"]) == draft["liturgical_data"]


@pytest.mark.asyncio
async def test_generation_does_not_fall_back_to_old_readings_when_requested_date_is_missing(monkeypatch):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    old = _full_reading_context("2026-12-06", "Vangelo precedente")
    calls = []

    class Generation:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    state = {
        "messages": [
            HumanMessage(content="Prepara un'omelia per il 2026-12-13"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "generate",
                        "name": "generate_homily",
                        "args": {
                            "liturgical_data": json.dumps(old["liturgical_data"]),
                            "occasion": "mass",
                        },
                    }
                ],
            ),
        ],
        "liturgical_context": old,
    }

    result = await graph.tools_node(state)

    assert calls == []
    assert "requested_readings_unavailable" in result["messages"][0].content
    assert result["liturgical_context"]["date"] == "2026-12-06"


@pytest.mark.asyncio
@pytest.mark.parametrize("generation_date", ["2026-12-06", "2026-12-13"])
async def test_failed_natural_date_fetch_cannot_generate_with_old_or_relabelled_sunday(monkeypatch, generation_date):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    old = _full_reading_context("2026-12-06", "Vangelo del 6 dicembre")
    supplied = _full_reading_context(generation_date, "Testo dal payload del modello")
    reading_calls = []
    generation_calls = []

    class Readings:
        async def ainvoke(self, args):
            reading_calls.append(args)
            return {"status": "error", "error": "upstream unavailable"}

    class Generation:
        async def ainvoke(self, args):
            generation_calls.append(args)
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    state = {
        "messages": [
            HumanMessage(content="Fammi l'omelia per domenica 13 dicembre"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "read",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": "2026-12-13"},
                    },
                    {
                        "id": "generate",
                        "name": "generate_homily",
                        "args": {
                            "liturgical_data": json.dumps(supplied["liturgical_data"]),
                            "occasion": "mass",
                        },
                    },
                ],
            ),
        ],
        "liturgical_context": old,
    }

    result = await graph.tools_node(state)

    assert reading_calls == [{"occasion": "mass", "date": "2026-12-13"}]
    assert generation_calls == []
    assert "requested_readings_unavailable" in result["messages"][1].content


@pytest.mark.asyncio
async def test_generation_pins_selected_readings_when_user_does_not_request_a_new_date(monkeypatch):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    old = _full_reading_context("2026-12-06", "Vangelo selezionato")
    fresh = _full_reading_context("2026-12-13", "Vangelo del 13 dicembre")
    observed = []

    class Generation:
        async def ainvoke(self, args):
            observed.append(args)
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    state = {
        "messages": [
            HumanMessage(content="Prepara un'omelia per bambini su queste letture"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "generate",
                        "name": "generate_homily",
                        "args": {"liturgical_data": json.dumps(fresh["liturgical_data"]), "occasion": "mass"},
                    }
                ],
            ),
        ],
        "liturgical_context": old,
    }

    await graph.tools_node(state)

    assert json.loads(observed[0]["liturgical_data"]) == old["liturgical_data"]


@pytest.mark.asyncio
async def test_mass_today_does_not_reuse_a_different_selected_sunday(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    today = tools._today_iso()
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "error", "error": "upstream unavailable"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Prepara un'omelia per la Messa di oggi"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "read",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": today},
                    }
                ],
            ),
        ],
        "liturgical_context": selected,
    }

    await graph.tools_node(state)

    assert calls == [{"occasion": "mass", "date": today}]


@pytest.mark.asyncio
async def test_implicit_relative_today_result_does_not_replace_selected_readings(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    today = tools._today_iso()
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    current = _full_reading_context(today, "Vangelo di oggi")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            return {
                "status": "success",
                "date": today,
                "occasion": "mass",
                "data": current["liturgical_data"],
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Oggi prepara una bozza per queste letture"),
            AIMessage(
                content="",
                tool_calls=[{"id": "read", "name": "get_liturgical_readings", "args": {"occasion": "mass", "date": "oggi"}}],
            ),
        ],
        "liturgical_context": selected,
    }

    result = await graph.tools_node(state)

    assert calls == [{"occasion": "mass", "date": "oggi"}]
    assert result["liturgical_context"]["date"] == "2026-12-06"
    assert graph.json_object(result["messages"][0].content)["date"] == today


@pytest.mark.asyncio
async def test_invalid_explicit_date_is_sent_to_liturgy_validation(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "error", "error": "invalid_date"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Quali sono le letture del 31 febbraio 2026?"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "read",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": "2026-02-31"},
                    }
                ],
            ),
        ],
        "liturgical_context": selected,
    }

    await graph.tools_node(state)

    assert calls == [{"occasion": "mass", "date": "2026-02-31"}]


@pytest.mark.asyncio
async def test_explicit_natural_date_matching_today_does_not_reuse_another_selection(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch, "2026-12-03")
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            fresh = _full_reading_context(args["date"], "Vangelo richiesto")
            return {
                "status": "success",
                "date": args["date"],
                "occasion": "mass",
                "data": fresh["liturgical_data"],
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    result = await graph.tools_node({
        "messages": [
            HumanMessage(content="Mostrami le letture del 3 dicembre 2026"),
            AIMessage(content="", tool_calls=[{
                "id": "read", "name": "get_liturgical_readings", "args": {"date": "2026-12-03"},
            }]),
        ],
        "liturgical_context": selected,
    })

    assert calls == [{"date": "2026-12-03"}]
    assert result["liturgical_context"]["date"] == "2026-12-03"


@pytest.mark.asyncio
async def test_natural_date_comparison_fetches_each_requested_date_across_rounds(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from chat_core import graph

    _freeze_today(monkeypatch, "2026-12-03")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            fresh = _full_reading_context(args["date"], f"Vangelo {args['date']}")
            return {
                "status": "success",
                "date": args["date"],
                "occasion": "mass",
                "data": fresh["liturgical_data"],
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    user = HumanMessage(content="Confronta le letture del 6 dicembre con le letture del 13 dicembre 2026")
    first_request = AIMessage(content="", tool_calls=[{
        "id": "first", "name": "get_liturgical_readings", "args": {"date": "2026-12-06"},
    }])
    first_round = await graph.tools_node({"messages": [user, first_request]})
    second_request = AIMessage(content="", tool_calls=[{
        "id": "second", "name": "get_liturgical_readings", "args": {"date": "2026-12-13"},
    }])

    second_round = await graph.tools_node({
        "messages": [user, first_request, *first_round["messages"], second_request],
        "liturgical_context": first_round["liturgical_context"],
        "requested_dates": first_round["requested_dates"],
    })

    assert calls == [{"date": "2026-12-06"}, {"date": "2026-12-13"}]
    assert second_round["liturgical_context"]["date"] == "2026-12-13"
    assert second_round["requested_dates"] == {"2026-12-06", "2026-12-13"}


@pytest.mark.asyncio
@pytest.mark.parametrize("second_date", ["quelle del 13 dicembre 2026", "quelle del 2026-12-13"])
async def test_generation_uses_the_second_verified_comparison_date(monkeypatch, second_date):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch, "2026-12-03")
    user_text = (
        "Confronta le letture del 6 dicembre 2026 con "
        f"{second_date} e prepara l'omelia per la seconda."
    )
    reading_calls = []
    generation_calls = []

    class Readings:
        async def ainvoke(self, args):
            reading_calls.append(args)
            day = args["date"]
            data = _full_reading_context(day, f"Vangelo {day}")["liturgical_data"]
            return {"status": "success", "date": day, "occasion": "mass", "data": data}

    class Generation:
        async def ainvoke(self, args):
            generation_calls.append(args)
            return {
                "status": "success",
                "data": {"homily": {"liturgical_date": "2026-12-13", "occasion": "mass"}},
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    user = HumanMessage(content=user_text)
    first_request = AIMessage(content="", tool_calls=[{
        "id": "first", "name": "get_liturgical_readings", "args": {"date": "2026-12-06"},
    }])
    first_round = await graph.tools_node({"messages": [user, first_request]})
    second_request = AIMessage(content="", tool_calls=[{
        "id": "second", "name": "get_liturgical_readings", "args": {"date": "2026-12-13"},
    }])
    second_round = await graph.tools_node({
        "messages": [user, first_request, *first_round["messages"], second_request],
        "liturgical_context": first_round["liturgical_context"],
        "requested_dates": first_round["requested_dates"],
    })
    generate_request = AIMessage(content="", tool_calls=[{
        "id": "generate",
        "name": "generate_homily",
        "args": {
            "occasion": "mass",
            "liturgical_data": json.dumps({"date": "2026-12-13", "occasion": "mass"}),
        },
    }])

    generated = await graph.tools_node({
        "messages": [
            user,
            first_request,
            *first_round["messages"],
            second_request,
            *second_round["messages"],
            generate_request,
        ],
        "liturgical_context": second_round["liturgical_context"],
        "requested_dates": second_round["requested_dates"],
    })

    assert reading_calls == [{"date": "2026-12-06"}, {"date": "2026-12-13"}]
    assert len(generation_calls) == 1
    assert json.loads(generation_calls[0]["liturgical_data"])["date"] == "2026-12-13"
    assert generated["homily_context"]["date"] == "2026-12-13"


@pytest.mark.asyncio
async def test_example_date_does_not_override_selected_readings(monkeypatch):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    calls = []

    class Generation:
        async def ainvoke(self, args):
            calls.append(args)
            return {
                "status": "success",
                "data": {"homily": {"liturgical_date": "2026-12-06", "occasion": "mass"}},
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    result = await graph.tools_node({
        "messages": [
            HumanMessage(content="Prepara l'omelia sulle letture selezionate. Per l'esempio usa quello del 13 dicembre 2025."),
            AIMessage(content="", tool_calls=[{
                "id": "generate",
                "name": "generate_homily",
                "args": {
                    "occasion": "mass",
                    "liturgical_data": json.dumps({"date": "2026-12-13", "occasion": "mass"}),
                },
            }]),
        ],
        "liturgical_context": selected,
    })

    assert len(calls) == 1
    assert json.loads(calls[0]["liturgical_data"])["date"] == "2026-12-06"
    assert result["homily_context"]["date"] == "2026-12-06"


@pytest.mark.asyncio
@pytest.mark.parametrize("discourse_date", ["13 dicembre 2025", "2025-12-13"])
async def test_later_discourse_date_does_not_replace_requested_readings(monkeypatch, discourse_date):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch, "2026-12-03")
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    readings_calls = []
    generation_calls = []

    class Readings:
        async def ainvoke(self, args):
            readings_calls.append(args)
            data = _full_reading_context(args["date"], "Vangelo richiesto")["liturgical_data"]
            return {"status": "success", "date": args["date"], "occasion": "mass", "data": data}

    class Generation:
        async def ainvoke(self, args):
            generation_calls.append(args)
            data = json.loads(args["liturgical_data"])
            return {
                "status": "success",
                "data": {"homily": {"liturgical_date": data["date"], "occasion": "mass"}},
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    user = HumanMessage(
        content=(
            "Prepara l'omelia per le letture del 6 dicembre 2026. "
            f"Confronta il discorso del vescovo con quello del {discourse_date}."
        )
    )
    reading_request = AIMessage(content="", tool_calls=[{
        "id": "read", "name": "get_liturgical_readings", "args": {"date": "2025-12-13"},
    }])
    first_round = await graph.tools_node({"messages": [user, reading_request], "liturgical_context": selected})
    generation_request = AIMessage(content="", tool_calls=[{
        "id": "generate",
        "name": "generate_homily",
        "args": {
            "occasion": "mass",
            "liturgical_data": json.dumps({"date": "2025-12-13", "occasion": "mass"}),
        },
    }])

    generated = await graph.tools_node({
        "messages": [user, reading_request, *first_round["messages"], generation_request],
        "liturgical_context": first_round["liturgical_context"],
        "requested_dates": first_round["requested_dates"],
    })

    assert readings_calls == []
    assert first_round["liturgical_context"]["date"] == "2026-12-06"
    assert len(generation_calls) == 1
    assert json.loads(generation_calls[0]["liturgical_data"])["date"] == "2026-12-06"
    assert generated["homily_context"]["date"] == "2026-12-06"


@pytest.mark.asyncio
async def test_generation_requires_retrieved_readings_for_explicit_new_date(monkeypatch):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    old = _full_reading_context("2026-12-06", "Vangelo precedente")
    fresh = _full_reading_context("2026-12-13", "Vangelo richiesto")
    observed = []

    class Generation:
        async def ainvoke(self, args):
            observed.append(args)
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    state = {
        "messages": [
            HumanMessage(content="Prepara un'omelia per il 2026-12-13"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "generate",
                        "name": "generate_homily",
                        "args": {
                            "liturgical_data": json.dumps({"status": "success", "data": fresh["liturgical_data"]}),
                            "occasion": "mass",
                        },
                    }
                ],
            ),
        ],
        "liturgical_context": old,
    }

    result = await graph.tools_node(state)

    assert observed == []
    assert "requested_readings_unavailable" in result["messages"][0].content


def test_current_date_is_treated_as_a_default_unless_the_user_requested_it():
    from chat_core import graph

    context = _full_reading_context("2099-12-06", "Vangelo selezionato")
    today = tools._today_iso()
    args = {"occasion": "mass", "date": today}

    assert graph._saved_readings_result(dict(args), context, set()) is not None
    assert graph._saved_readings_result({**args, "date": "oggi"}, context, set()) is None
    assert graph._saved_readings_result({**args, "date": "oggi"}, context, {today}) is None
    assert graph._saved_readings_result(dict(args), context, {today}) is None


def test_today_is_explicit_only_when_tied_to_a_readings_request():
    from chat_core.context import is_today_readings_request

    assert is_today_readings_request("Quali sono le letture di oggi?")
    assert is_today_readings_request("Prepara un'omelia per la Messa di oggi")
    assert is_today_readings_request("Confronta oggi con il 13 dicembre")
    assert not is_today_readings_request("Oggi prepara una bozza per queste letture")


@pytest.mark.asyncio
async def test_explicit_iso_date_can_replace_selected_readings(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    old = _full_reading_context("2026-12-06", "Vangelo precedente")
    fresh = _full_reading_context("2026-12-13", "Vangelo del 13 dicembre")
    observed = []

    class Readings:
        async def ainvoke(self, args):
            observed.append(args)
            return {"status": "success", "date": "2026-12-13", "occasion": "mass", "data": fresh["liturgical_data"]}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Quali sono le letture del 2026-12-13?"),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "read", "name": "get_liturgical_readings", "args": {"occasion": "sunday", "date": "2026-12-13"}}
                ],
            ),
        ],
        "liturgical_context": old,
    }

    result = await graph.tools_node(state)

    assert observed == [{"occasion": "sunday", "date": "2026-12-13"}]
    assert result["liturgical_context"]["date"] == "2026-12-13"


@pytest.mark.asyncio
async def test_explicit_date_fills_a_missing_reading_tool_date(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    fresh = _full_reading_context("2026-12-13", "Vangelo richiesto")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "success", "date": args["date"], "occasion": "mass", "data": fresh["liturgical_data"]}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Quali sono le letture del 2026-12-13?"),
            AIMessage(
                content="",
                tool_calls=[{"id": "read", "name": "get_liturgical_readings", "args": {"occasion": "mass"}}],
            ),
        ],
        "liturgical_context": selected,
    }

    result = await graph.tools_node(state)

    assert calls == [{"occasion": "mass", "date": "2026-12-13"}]
    assert result["liturgical_context"]["date"] == "2026-12-13"


@pytest.mark.asyncio
async def test_explicit_iso_date_still_overrides_after_a_preliminary_tool(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    requested = _full_reading_context("2026-12-13", "Vangelo richiesto")
    reading_calls = []
    responses = [
        AIMessage(
            content="",
            tool_calls=[{"id": "today", "name": "get_current_date", "args": {}}],
        ),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "id": "read",
                    "name": "get_liturgical_readings",
                    "args": {"occasion": "mass", "date": "2026-12-06"},
                }
            ],
        ),
        AIMessage(content="Ecco le letture richieste."),
    ]

    class Model:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            return responses.pop(0)

    class CurrentDate:
        async def ainvoke(self, args):
            return {"date": "2026-12-03"}

    class Readings:
        async def ainvoke(self, args):
            reading_calls.append(args)
            return {
                "status": "success",
                "date": args["date"],
                "occasion": "mass",
                "data": requested["liturgical_data"],
            }

    monkeypatch.setattr(graph, "get_llm", lambda: Model())
    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_current_date", CurrentDate())
    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    runnable = await graph.create_graph()

    result = await runnable.ainvoke(
        {
            "messages": [HumanMessage(content="Quali sono le letture del 2026-12-13?")],
            "liturgical_context": selected,
        },
        config={"recursion_limit": 15},
    )

    assert reading_calls == [{"occasion": "mass", "date": "2026-12-13"}]
    assert result["liturgical_context"]["date"] == "2026-12-13"


@pytest.mark.asyncio
async def test_later_today_reading_is_preserved_in_a_comparison(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    today = tools._today_iso()
    first = _full_reading_context("2026-12-13", "Vangelo del 13 dicembre")
    current = _full_reading_context(today, "Vangelo di oggi")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            readings = first if args["date"] == "2026-12-13" else current
            return {
                "status": "success",
                "date": args["date"],
                "occasion": "mass",
                "data": readings["liturgical_data"],
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Confronta le letture del 2026-12-13 con quelle di oggi"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "read-today",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": today},
                    }
                ],
            ),
        ],
        "liturgical_context": first,
        "requested_dates": {"2026-12-13"},
    }

    result = await graph.tools_node(state)

    assert calls == [{"occasion": "mass", "date": today}]
    assert result["liturgical_context"]["date"] == today


@pytest.mark.asyncio
@pytest.mark.parametrize("model_date", ["2026-12-03", "oggi", "2026-12-06"])
async def test_explicit_iso_date_overrides_one_model_supplied_reading_date(monkeypatch, model_date):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    requested = _full_reading_context("2026-12-13", "Vangelo richiesto")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            return {
                "status": "success",
                "date": args["date"],
                "occasion": "mass",
                "data": requested["liturgical_data"],
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Quali sono le letture del 2026-12-13?"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "read",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": model_date},
                    }
                ],
            ),
        ],
        "liturgical_context": selected,
    }

    result = await graph.tools_node(state)

    assert calls == [{"occasion": "mass", "date": "2026-12-13"}]
    assert result["liturgical_context"]["date"] == "2026-12-13"


@pytest.mark.asyncio
async def test_failed_reading_keeps_effective_date_and_successful_retry_unblocks_generation(monkeypatch):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    requested = _full_reading_context("2026-12-13", "Vangelo richiesto")
    reading_calls = []
    generation_calls = []
    responses = [
        AIMessage(
            content="",
            tool_calls=[
                {"id": "read-1", "name": "get_liturgical_readings", "args": {"occasion": "mass"}}
            ],
        ),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "id": "generate-1",
                    "name": "generate_homily",
                    "args": {"occasion": "mass", "liturgical_data": json.dumps(requested["liturgical_data"])},
                }
            ],
        ),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "id": "read-2",
                    "name": "get_liturgical_readings",
                    "args": {"occasion": "mass", "date": "2026-12-13"},
                }
            ],
        ),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "id": "generate-2",
                    "name": "generate_homily",
                    "args": {"occasion": "mass", "liturgical_data": json.dumps(requested["liturgical_data"])},
                }
            ],
        ),
        AIMessage(content="Omelia pronta"),
    ]

    class Model:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            return responses.pop(0)

    class Readings:
        async def ainvoke(self, args):
            reading_calls.append(args)
            if len(reading_calls) == 1:
                return {"status": "error", "date": args["date"], "error": "upstream unavailable"}
            return {
                "status": "success",
                "date": args["date"],
                "occasion": "mass",
                "data": requested["liturgical_data"],
            }

    class Generation:
        async def ainvoke(self, args):
            generation_calls.append(args)
            return {
                "status": "success",
                "data": {"homily": {"liturgical_date": "2026-12-13", "occasion": "mass"}},
            }

    monkeypatch.setattr(graph, "get_llm", lambda: Model())
    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    runnable = await graph.create_graph()
    result = await runnable.ainvoke(
        {
            "messages": [HumanMessage(content="Quali sono le letture del 2026-12-13?")],
            "liturgical_context": selected,
        },
        config={"recursion_limit": 15},
    )

    assert reading_calls == [
        {"occasion": "mass", "date": "2026-12-13"},
        {"occasion": "mass", "date": "2026-12-13"},
    ]
    assert len(generation_calls) == 1
    assert json.loads(generation_calls[0]["liturgical_data"]) == requested["liturgical_data"]
    assert result["failed_readings"] == set()
    assert result["liturgical_context"]["date"] == "2026-12-13"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user_text",
    [
        "Prepara un'omelia per il 2026-12-13",
        "Quali sono le letture di domenica prossima?",
    ],
)
async def test_failed_requested_date_cannot_be_replaced_by_model_fallback(monkeypatch, user_text):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "error", "date": args["date"], "error": "upstream unavailable"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content=user_text),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "fallback-read",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": "2026-12-03"},
                    }
                ],
            ),
        ],
        "requested_dates": {"2026-12-13"},
        "failed_readings": {("mass", "2026-12-13")},
    }

    result = await graph.tools_node(state)

    assert calls == [{"occasion": "mass", "date": "2026-12-13"}]
    assert result["requested_dates"] == {"2026-12-13"}
    assert result["failed_readings"] == {("mass", "2026-12-13")}


@pytest.mark.asyncio
async def test_today_reading_retry_stays_on_today(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    today = "2026-12-03"
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "error", "date": args["date"], "error": "upstream unavailable"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Prepara un'omelia per la Messa di oggi"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "tomorrow-fallback",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": "2026-12-04"},
                    }
                ],
            ),
        ],
        "requested_dates": {today},
        "failed_readings": {("mass", today)},
    }

    result = await graph.tools_node(state)

    assert calls == [{"occasion": "mass", "date": today}]
    assert result["requested_dates"] == {today}


def test_requested_reading_dates_uses_the_graph_clock_for_today(monkeypatch):
    from datetime import date as real_date

    from chat_core import context

    class HostDate:
        @classmethod
        def today(cls):
            return real_date(2026, 12, 6)

    monkeypatch.setattr(context, "date", HostDate)
    result = context.requested_reading_dates(
        "Prepara un'omelia per la Messa di oggi",
        [{"name": "get_liturgical_readings", "args": {"date": "2026-12-04"}}],
        today="2026-12-03",
    )

    assert result == {"2026-12-03"}


def test_reading_ordinals_do_not_turn_one_explicit_sunday_into_two_dates():
    from chat_core.context import pinned_reading_date, requested_reading_dates

    user_text = "Confronta la prima e la seconda lettura di domenica 2026-12-06"
    tool_calls = [{"name": "get_liturgical_readings", "args": {"date": "2026-12-03"}}]

    assert pinned_reading_date(user_text, today="2026-12-03") == "2026-12-06"
    assert requested_reading_dates(user_text, tool_calls, today="2026-12-03") == {"2026-12-06"}


def test_multiple_explicit_reading_dates_remain_distinct():
    from chat_core.context import pinned_reading_date, requested_reading_dates

    user_text = "Confronta le letture del 2026-12-06 e del 2026-12-25"
    tool_calls = [
        {"name": "get_liturgical_readings", "args": {"date": "2026-12-06"}},
        {"name": "get_liturgical_readings", "args": {"date": "2026-12-25"}},
    ]

    assert pinned_reading_date(user_text, today="2026-12-03") is None
    assert requested_reading_dates(user_text, tool_calls, today="2026-12-03") == {
        "2026-12-06",
        "2026-12-25",
    }


@pytest.mark.parametrize(
    "user_text",
    [
        "Confronta le letture del 2026-12-06 con Marco 1,1-8",
        "Confronta il Vangelo di Luca e le altre letture del 2026-12-06",
        "Confronta il Vangelo di Luca del 2026-12-06 con la prima lettura dello stesso giorno",
    ],
)
def test_scripture_references_do_not_become_a_second_celebration_date(user_text):
    from chat_core.context import pinned_reading_date

    assert pinned_reading_date(user_text, today="2026-12-03") == "2026-12-06"


def test_comparing_reading_texts_for_one_celebration_keeps_one_explicit_date():
    from chat_core.context import pinned_reading_date, requested_reading_dates

    user_text = "Confronta il Vangelo e le letture del 2026-12-06"
    tool_calls = [{"name": "get_liturgical_readings", "args": {"date": "2026-12-03"}}]

    assert pinned_reading_date(user_text, today="2026-12-03") == "2026-12-06"
    assert requested_reading_dates(user_text, tool_calls, today="2026-12-03") == {"2026-12-06"}


@pytest.mark.asyncio
async def test_anaphoric_readings_do_not_authorize_an_unmentioned_date(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    observed = []
    selected = _full_reading_context("2026-12-06", "Vangelo richiesto")

    class Readings:
        async def ainvoke(self, args):
            observed.append(args)
            return {"status": "success", "date": args["date"], "occasion": "mass", "data": selected["liturgical_data"]}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    result = await graph.tools_node({
        "messages": [
            HumanMessage(content="Confronta le letture del 2026-12-06 con quelle che ti ho incollato."),
            AIMessage(content="", tool_calls=[{
                "id": "read", "name": "get_liturgical_readings",
                "args": {"occasion": "mass", "date": "2026-12-25"},
            }]),
        ],
    })

    assert observed == [{"occasion": "mass", "date": "2026-12-06"}]
    assert result["requested_dates"] == {"2026-12-06"}
    assert result["liturgical_context"]["date"] == "2026-12-06"


@pytest.mark.parametrize(
    "user_text",
    [
        "Cita il discorso del 2026-11-07 e prepara un'omelia per il 2026-12-13",
        "Cita l'omelia del 7 novembre e prepara un'omelia per il 2026-12-13",
        "Prepara un'omelia per il 2026-12-13 e cita il discorso del 2026-11-07",
    ],
)
def test_cited_source_date_does_not_hide_requested_homily_date(user_text):
    from chat_core.context import requested_reading_dates

    result = requested_reading_dates(
        user_text,
        [{"name": "get_liturgical_readings", "args": {"date": "2026-12-13"}}],
        prior_dates={"2026-12-06"},
        today="2026-12-03",
    )

    assert result == {"2026-12-13"}


@pytest.mark.parametrize(
    ("user_text", "expected"),
    [
        (
            "Prepara un'omelia su queste letture e cita un discorso di Papa Francesco del 2016-11-20",
            None,
        ),
        (
            "Prepara un'omelia su queste letture e cita un’omelia del 2016-11-20",
            None,
        ),
        (
            "Cita il discorso del 2026-11-06, menziona il testo del 2026-11-07 "
            "e prepara un'omelia per il 2026-12-13",
            "2026-12-13",
        ),
        ("Cita il testo del Vangelo del 2026-12-13 e spiegamelo", "2026-12-13"),
        ("Cita il discorso di Francesco nell'omelia del 2026-12-13", "2026-12-13"),
    ],
)
def test_citation_dates_do_not_override_the_selected_or_requested_readings(user_text, expected):
    from chat_core.context import pinned_reading_date, requested_reading_dates

    prior_dates = {"2026-12-06"}
    today = "2026-12-03"
    assert pinned_reading_date(user_text, prior_dates, today=today) == expected

    result = requested_reading_dates(
        user_text,
        [{"name": "get_liturgical_readings", "args": {"date": "2026-12-13"}}],
        prior_dates=prior_dates,
        today=today,
    )

    assert result == ({expected} if expected else {"2026-12-06", "2026-12-13"})


@pytest.mark.parametrize(
    ("user_text", "expected"),
    [
        ("Cita il Vangelo di oggi e spiegamelo", "2026-12-03"),
        ("Cita il Vangelo di domani e spiegamelo", "2026-12-04"),
        ("Cita il Vangelo del 2026-12-13 e spiegamelo", "2026-12-13"),
        ("Explain today's Gospel", "2026-12-03"),
        ("Explain tomorrow's Gospel", "2026-12-04"),
        ("Explain today’s Gospel", "2026-12-03"),
        ("Explain tomorrow’s Gospel", "2026-12-04"),
        ("For today’s Mass, prepare a homily", "2026-12-03"),
    ],
)
def test_date_for_requested_gospel_overrides_an_earlier_selection(user_text, expected):
    from chat_core.context import requested_reading_dates

    result = requested_reading_dates(
        user_text,
        [{"name": "get_liturgical_readings", "args": {"date": "2026-12-06"}}],
        prior_dates={"2026-12-06"},
        today="2026-12-03",
    )

    assert result == {expected}


@pytest.mark.asyncio
async def test_implicit_today_after_a_cached_reading_keeps_the_selected_date(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "success", "date": args["date"], "data": selected["liturgical_data"]}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Fammi un'omelia per bambini"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "implicit-today",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": "2026-12-03"},
                    }
                ],
            ),
        ],
        "liturgical_context": selected,
    }

    result = await graph.tools_node(state)

    assert calls == []
    assert result["liturgical_context"]["date"] == "2026-12-06"


@pytest.mark.asyncio
async def test_natural_date_correction_can_replace_an_earlier_wrong_lookup(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    selected = _full_reading_context("2026-12-06", "Vangelo del primo tentativo")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            corrected = _full_reading_context(args["date"], "Vangelo corretto")
            return {
                "status": "success",
                "date": args["date"],
                "occasion": "mass",
                "data": corrected["liturgical_data"],
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Prepara un'omelia per domenica 13 dicembre"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "corrected-date",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": "2026-12-13"},
                    }
                ],
            ),
        ],
        "liturgical_context": selected,
        "requested_dates": {"2026-12-06"},
        "failed_readings": {("mass", "2026-12-06")},
    }

    result = await graph.tools_node(state)

    assert calls == [{"occasion": "mass", "date": "2026-12-13"}]
    assert result["liturgical_context"]["date"] == "2026-12-13"


@pytest.mark.asyncio
async def test_thematic_comparison_does_not_unpin_an_explicit_reading_date(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "error", "date": args["date"], "error": "upstream unavailable"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(
                content="Prepara un'omelia per il 2026-12-13 e confronta il fariseo e il pubblicano"
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "thematic-fallback",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": "2026-12-03"},
                    }
                ],
            ),
        ],
        "requested_dates": {"2026-12-13"},
        "failed_readings": {("mass", "2026-12-13")},
    }

    result = await graph.tools_node(state)

    assert calls == [{"occasion": "mass", "date": "2026-12-13"}]
    assert result["requested_dates"] == {"2026-12-13"}


@pytest.mark.asyncio
async def test_single_explicit_date_stays_pinned_across_batched_reading_calls(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            if len(calls) == 1:
                return {"status": "error", "date": args["date"], "error": "upstream unavailable"}
            data = _full_reading_context("2026-12-13", "Vangelo richiesto")
            return {"status": "success", "date": args["date"], "occasion": "mass", "data": data["liturgical_data"]}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Prepara un'omelia per il 2026-12-13"),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "requested", "name": "get_liturgical_readings", "args": {"date": "2026-12-13"}},
                    {"id": "fallback", "name": "get_liturgical_readings", "args": {"date": "2026-12-03"}},
                ],
            ),
        ]
    }

    result = await graph.tools_node(state)

    assert calls == [
        {"date": "2026-12-13"},
        {"date": "2026-12-13"},
    ]
    assert result["liturgical_context"]["date"] == "2026-12-13"
    assert result["requested_dates"] == {"2026-12-13"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user_text",
    [
        "Prepara un'omelia sulle letture selezionate e cita il discorso del 2026-12-13",
        "Prepara un'omelia sulle letture selezionate e cita l'omelia del 13 dicembre",
    ],
)
async def test_date_citation_does_not_block_selected_readings(monkeypatch, user_text):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    calls = []

    class Generation:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    state = {
        "messages": [
            HumanMessage(content=user_text),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "generate",
                        "name": "generate_homily",
                        "args": {
                            "occasion": "mass",
                            "liturgical_data": json.dumps(selected["liturgical_data"]),
                        },
                    }
                ],
            ),
        ],
        "liturgical_context": selected,
    }

    result = await graph.tools_node(state)

    assert len(calls) == 1
    assert result["messages"][0].content != "requested_readings_unavailable"


@pytest.mark.asyncio
async def test_explicit_and_relative_reading_dates_form_a_comparison_without_a_compare_verb(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            data = _full_reading_context(args["date"], f"Vangelo {args['date']}")
            return {"status": "success", "date": args["date"], "occasion": "mass", "data": data["liturgical_data"]}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Mostrami le letture del 2026-12-13 e della domenica precedente"),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "requested", "name": "get_liturgical_readings", "args": {"date": "2026-12-13"}},
                    {"id": "previous", "name": "get_liturgical_readings", "args": {"date": "2026-12-06"}},
                ],
            ),
        ]
    }

    result = await graph.tools_node(state)

    assert calls == [{"date": "2026-12-13"}, {"date": "2026-12-06"}]
    assert result["requested_dates"] == {"2026-12-13", "2026-12-06"}


@pytest.mark.asyncio
async def test_tomorrow_request_can_correct_a_date_inferred_from_an_earlier_lookup(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "error", "date": args["date"], "error": "upstream unavailable"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Prepara un'omelia per la Messa di domani"),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "corrected-tomorrow", "name": "get_liturgical_readings", "args": {"date": "domani"}}
                ],
            ),
        ],
        "requested_dates": {"2026-12-05"},
        "failed_readings": {("mass", "2026-12-05")},
    }

    result = await graph.tools_node(state)

    assert calls == [{"date": "2026-12-04"}]
    assert result["requested_dates"] == {"2026-12-04"}
    assert result["failed_readings"] == {("mass", "2026-12-05"), ("mass", "2026-12-04")}


@pytest.mark.asyncio
async def test_first_comparison_lookup_keeps_the_second_requested_date(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "error", "date": args["date"], "error": "upstream unavailable"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Confronta le letture del 2026-12-06 con la domenica successiva"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "read-next",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": "2026-12-13"},
                    }
                ],
            ),
        ],
        "liturgical_context": selected,
    }

    result = await graph.tools_node(state)

    assert calls == [{"occasion": "mass", "date": "2026-12-13"}]
    assert result["requested_dates"] == {"2026-12-06", "2026-12-13"}


@pytest.mark.asyncio
async def test_natural_date_does_not_trust_unverified_homily_readings(monkeypatch):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    requested = _full_reading_context("2026-12-13", "Vangelo del 13 dicembre")
    calls = []

    class Generation:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    state = {
        "messages": [
            HumanMessage(content="Prepara un'omelia per domenica 13 dicembre"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "generate",
                        "name": "generate_homily",
                        "args": {
                            "occasion": "mass",
                            "liturgical_data": json.dumps(requested["liturgical_data"]),
                        },
                    }
                ],
            ),
        ],
        "liturgical_context": selected,
    }

    result = await graph.tools_node(state)

    assert calls == []
    assert "requested_readings_unavailable" in result["messages"][0].content


@pytest.mark.asyncio
@pytest.mark.parametrize("has_mass_context", [False, True])
async def test_ritual_homily_does_not_require_mass_date_context(monkeypatch, has_mass_context):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    calls = []

    class Generation:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    state = {
        "messages": [
            HumanMessage(content="Prepara un'omelia per il matrimonio del 13 dicembre"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "generate",
                        "name": "generate_homily",
                        "args": {
                            "occasion": "marriage",
                            "liturgical_data": json.dumps(
                                {"occasion": "marriage", "readings": [{"text": "lettura scelta"}]}
                            ),
                        },
                    }
                ],
            ),
        ]
    }
    if has_mass_context:
        state["liturgical_context"] = _full_reading_context("2026-12-06", "Vangelo della domenica")

    await graph.tools_node(state)

    assert len(calls) == 1


@pytest.mark.asyncio
async def test_later_relative_reading_date_is_preserved_in_a_comparison(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "error", "date": args["date"], "error": "upstream unavailable"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Confronta le letture del 2026-12-06 con la domenica successiva"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "read-next",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": "2026-12-13"},
                    }
                ],
            ),
        ],
        "liturgical_context": selected,
        "requested_dates": {"2026-12-06"},
    }

    await graph.tools_node(state)

    assert calls == [{"occasion": "mass", "date": "2026-12-13"}]


@pytest.mark.asyncio
async def test_date_mentioned_as_a_citation_does_not_change_selected_readings(monkeypatch):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    calls = []

    class Generation:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    state = {
        "messages": [
            HumanMessage(content="Prepara l'omelia per queste letture e cita l'11 settembre"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "generate",
                        "name": "generate_homily",
                        "args": {
                            "occasion": "mass",
                            "liturgical_data": json.dumps(selected["liturgical_data"]),
                        },
                    }
                ],
            ),
        ],
        "liturgical_context": selected,
    }

    await graph.tools_node(state)

    assert len(calls) == 1
    assert json.loads(calls[0]["liturgical_data"]) == selected["liturgical_data"]


@pytest.mark.asyncio
async def test_explicit_celebration_today_updates_selected_readings(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    today = tools._today_iso()
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    current = _full_reading_context(today, "Vangelo della celebrazione odierna")

    class Readings:
        async def ainvoke(self, args):
            return {
                "status": "success",
                "date": today,
                "occasion": "mass",
                "data": current["liturgical_data"],
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Prepara un'omelia per la celebrazione odierna"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "read",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": "oggi"},
                    }
                ],
            ),
        ],
        "liturgical_context": selected,
    }

    result = await graph.tools_node(state)

    assert result["liturgical_context"]["date"] == today


@pytest.mark.asyncio
async def test_successful_ritual_reading_collection_does_not_block_homily(monkeypatch):
    import json

    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from chat_core import graph

    result = {
        "output": {
            "status": "success",
            "source": "lectionary",
            "occasion": "marriage",
            "data": {"lectionary": [{"reference": "Tb 8,4-8", "text": "lettura scelta"}]},
        }
    }
    generation_calls = []

    class Generation:
        async def ainvoke(self, args):
            generation_calls.append(args)
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    state = {
        "messages": [
            HumanMessage(content="Prepara un'omelia per un matrimonio"),
            AIMessage(
                content="",
                tool_calls=[{"id": "read", "name": "get_liturgical_readings", "args": {"occasion": "marriage"}}],
            ),
            ToolMessage(content=json.dumps(result), tool_call_id="read", name="get_liturgical_readings"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "generate",
                        "name": "generate_homily",
                        "args": {
                            "occasion": "marriage",
                            "liturgical_data": json.dumps(
                                {
                                    "occasion": "marriage",
                                    "first_reading": {"reference": "Tb 8,4-8", "text": "lettura scelta"},
                                    "psalm": {"reference": "Sal 128", "text": "salmo scelto"},
                                    "gospel": {"reference": "Mt 19", "text": "vangelo scelto"},
                                }
                            ),
                        },
                    }
                ],
            ),
        ]
    }

    await graph.tools_node(state)

    assert len(generation_calls) == 1


@pytest.mark.asyncio
async def test_relative_and_explicit_reading_dates_reach_liturgy_unchanged(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch)
    selected = _full_reading_context("2026-12-06", "Vangelo selezionato")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "error", "error": "upstream unavailable"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    state = {
        "messages": [
            HumanMessage(content="Confronta oggi con il 2026-12-13"),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "today", "name": "get_liturgical_readings", "args": {"occasion": "mass", "date": "oggi"}},
                    {
                        "id": "sunday",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "mass", "date": "2026-12-13"},
                    },
                ],
            ),
        ],
        "liturgical_context": selected,
    }

    await graph.tools_node(state)

    assert calls == [
        {"occasion": "mass", "date": "oggi"},
        {"occasion": "mass", "date": "2026-12-13"},
    ]


@pytest.mark.asyncio
async def test_new_reading_selection_does_not_change_context_for_refining_existing_draft(monkeypatch):
    import json

    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from chat_core import graph

    selected = _full_reading_context("2026-12-13", "Vangelo selezionato")
    draft = _full_reading_context("2026-12-06", "Vangelo della bozza")
    reading_calls = []
    observed = []

    class Readings:
        async def ainvoke(self, args):
            reading_calls.append(args)
            return {
                "status": "success",
                "date": "2026-12-13",
                "occasion": "mass",
                "data": selected["liturgical_data"],
            }

    class Refinement:
        async def ainvoke(self, args):
            observed.append(args)
            return {
                "status": "success",
                "data": {"homily": {"liturgical_date": "2026-12-06", "occasion": "mass"}},
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    monkeypatch.setitem(graph.TOOLS_REGISTRY, "refine_homily", Refinement())
    state = {
        "messages": [
            HumanMessage(content="Prepara per domenica 13 dicembre e rivedi la bozza precedente"),
            ToolMessage(content="Sunday, December 13, 2026", tool_call_id="date", name="calculate_date"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "read",
                        "name": "get_liturgical_readings",
                        "args": {"occasion": "sunday", "date": "2026-12-13"},
                    },
                    {
                        "id": "refine",
                        "name": "refine_homily",
                        "args": {
                            "liturgical_data": json.dumps(selected["liturgical_data"]),
                            "occasion": "mass",
                            "existing_draft": "Omelia del 6 dicembre",
                        },
                    },
                ],
            ),
        ],
        "liturgical_context": draft,
        "homily_context": draft,
    }

    result = await graph.tools_node(state)

    assert reading_calls == [{"occasion": "sunday", "date": "2026-12-13"}]
    assert json.loads(observed[0]["liturgical_data"]) == draft["liturgical_data"]
    assert result["liturgical_context"]["date"] == "2026-12-13"
    assert result["homily_context"]["date"] == "2026-12-06"


@pytest.mark.asyncio
async def test_mass_generation_recovers_real_readings_instead_of_model_text(monkeypatch):
    import json
    from langchain_core.messages import AIMessage, HumanMessage
    from chat_core import graph, remote_agents

    day = "2026-12-06"
    fabricated = _full_reading_context(day, "MODEL INVENTED TEXT")["liturgical_data"]
    verified = _full_reading_context(day, "RETRIEVED TEXT")["liturgical_data"]
    retrievals = []
    requests = []

    async def retrieve(occasion, date):
        retrievals.append((occasion, date))
        return {"status": "success", "data": verified}

    async def compose(url, payload, *, timeout):
        requests.append(payload)
        return {
            "status": "success",
            "data": {"homily": {"liturgical_date": day, "occasion": "mass"}},
            "_retrieved_readings": fabricated,
        }

    monkeypatch.setattr(tools, "request_liturgical_data", retrieve)
    monkeypatch.setattr(remote_agents, "request_homily", compose)
    result = await graph.tools_node({
        "messages": [
            HumanMessage(content="Prepara un'omelia"),
            AIMessage(content="", tool_calls=[{
                "id": "generate", "name": "generate_homily",
                "args": {"occasion": "mass", "liturgical_data": json.dumps(fabricated)},
            }]),
        ],
    })
    assert retrievals == [("mass", day)]
    assert requests[0]["liturgical_data"]["gospel"]["text"] == "RETRIEVED TEXT"
    assert result["homily_context"]["readings_source"] == "liturgy"
    assert result["homily_context"]["liturgical_data"]["gospel"]["text"] == "RETRIEVED TEXT"
    assert "_retrieved_readings" not in result["messages"][0].content


@pytest.mark.asyncio
async def test_mass_generation_without_verified_context_fails_if_recovery_fails(monkeypatch):
    import json
    from langchain_core.messages import AIMessage, HumanMessage
    from chat_core import graph, remote_agents

    fabricated = _full_reading_context("2026-12-06", "MODEL INVENTED TEXT")["liturgical_data"]

    async def retrieve(occasion, date):
        return {"status": "error", "error": "upstream unavailable"}

    async def compose(*args, **kwargs):
        pytest.fail("Unverified readings must not reach Homily Agent")

    monkeypatch.setattr(tools, "request_liturgical_data", retrieve)
    monkeypatch.setattr(remote_agents, "request_homily", compose)
    result = await graph.tools_node({
        "messages": [
            HumanMessage(content="Prepara un'omelia"),
            AIMessage(content="", tool_calls=[{
                "id": "generate", "name": "generate_homily",
                "args": {"occasion": "mass", "liturgical_data": json.dumps(fabricated)},
            }]),
        ],
    })
    assert result["liturgical_context"] is None
    assert result["homily_context"] is None
    assert "incompleti" in result["messages"][0].content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user_text,changes,expected",
    [
        ("Cambia l'esempio", None, {"target_word_count": 240, "max_word_count": 240}),
        ("Omelia di 5 minuti", None, {"target_word_count": 600}),
        ("Rendila breve", {"length": "short"}, {"length": "short"}),
        ("Riscrivi questa omelia mantenendo il palloncino e la parabola, ma senza superare 900 parole.",
         None, {"target_word_count": 900, "max_word_count": 900}),
    ],
)
async def test_refinement_preserves_length_until_explicit_change(monkeypatch, user_text, changes, expected):
    import json
    from langchain_core.messages import AIMessage, HumanMessage
    from chat_core import graph

    day = "2026-12-06"
    draft = _full_reading_context(day, "RETRIEVED TEXT")
    draft["preferences"] = {"tone": "formal", "target_word_count": 240, "max_word_count": 240}
    observed = []

    async def refine(data, occasion, preferences, existing_draft):
        observed.append(preferences)
        return {"status": "success", "data": {"homily": {"liturgical_date": day, "occasion": "mass"}}}

    monkeypatch.setattr(tools, "request_homily_refinement", refine)
    args = {"occasion": "mass", "liturgical_data": "{}", "existing_draft": "Draft"}
    if changes:
        args["preference_changes"] = json.dumps(changes)
    result = await graph.tools_node({
        "messages": [
            HumanMessage(content=user_text),
            AIMessage(content="", tool_calls=[{"id": "refine", "name": "refine_homily", "args": args}]),
        ],
        "homily_context": draft,
    })
    assert observed == [{"tone": "formal", **expected}]
    assert result["homily_context"]["preferences"] == observed[0]


@pytest.mark.asyncio
async def test_second_same_turn_reading_date_is_selected_from_cumulative_tool_history(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch, "2026-12-06")
    first = _full_reading_context("2026-11-29", "FIRST CELEBRATION")
    second = _full_reading_context("2026-12-06", "SECOND CELEBRATION")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            data = first if args["date"] == "2026-11-29" else second
            return {"status": "success", "date": args["date"], "occasion": "mass", "data": data["liturgical_data"]}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    user_message = HumanMessage(content="Mostrami le letture di queste due celebrazioni")
    first_request = AIMessage(
        content="",
        tool_calls=[{
            "id": "first",
            "name": "get_liturgical_readings",
            "args": {"occasion": "mass", "date": "2026-11-29"},
        }],
    )
    first_round = await graph.tools_node({"messages": [user_message, first_request]})
    second_request = AIMessage(
        content="",
        tool_calls=[{
            "id": "second",
            "name": "get_liturgical_readings",
            "args": {"occasion": "mass", "date": "2026-12-06"},
        }],
    )

    second_round = await graph.tools_node({
        "messages": [user_message, first_request, *first_round["messages"], second_request],
        "liturgical_context": first_round["liturgical_context"],
        "requested_dates": first_round["requested_dates"],
    })

    assert calls == [
        {"occasion": "mass", "date": "2026-11-29"},
        {"occasion": "mass", "date": "2026-12-06"},
    ]
    assert second_round["requested_dates"] == {"2026-11-29", "2026-12-06"}
    assert second_round["liturgical_context"] == second


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user_text",
    [
        "Confronta prima e seconda domenica di Avvento e prepara l'omelia per la seconda.",
        "Mostrami le letture della prima e della seconda domenica di Avvento e prepara l'omelia per la seconda.",
    ],
)
async def test_multi_round_comparison_uses_the_second_readings_for_generation(monkeypatch, user_text):
    import json

    from langchain_core.messages import AIMessage, HumanMessage
    from chat_core import graph

    _freeze_today(monkeypatch, "2026-12-06")
    first = _full_reading_context("2026-11-29", "FIRST SUNDAY")
    second = _full_reading_context("2026-12-06", "SECOND SUNDAY")
    reading_calls = []
    homily_calls = []

    class Readings:
        async def ainvoke(self, args):
            reading_calls.append(args)
            day = args["date"]
            data = first if day == "2026-11-29" else second
            return {"status": "success", "data": data["liturgical_data"]}

    class Generation:
        async def ainvoke(self, args):
            homily_calls.append(json.loads(args["liturgical_data"]))
            return {
                "status": "success",
                "data": {"homily": {"liturgical_date": "2026-12-06", "occasion": "mass"}},
            }

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())

    user_message = HumanMessage(content=user_text)
    first_request = AIMessage(content="", tool_calls=[{
        "id": "first", "name": "get_liturgical_readings",
        "args": {"occasion": "mass", "date": "2026-11-29"},
    }])
    first_round = await graph.tools_node({"messages": [user_message, first_request]})
    second_request = AIMessage(content="", tool_calls=[{
        "id": "second", "name": "get_liturgical_readings",
        "args": {"occasion": "mass", "date": "2026-12-06"},
    }])
    messages_before_second = [user_message, first_request, *first_round["messages"]]
    second_round = await graph.tools_node({
        "messages": [*messages_before_second, second_request],
        "liturgical_context": first_round["liturgical_context"],
        "requested_dates": first_round["requested_dates"],
    })
    generation_request = AIMessage(content="", tool_calls=[{
        "id": "generate",
        "name": "generate_homily",
        "args": {
            "occasion": "mass",
            "liturgical_data": json.dumps({"date": "2026-12-06", "occasion": "mass"}),
        },
    }])
    generation = await graph.tools_node({
        "messages": [*messages_before_second, second_request, *second_round["messages"], generation_request],
        "liturgical_context": second_round["liturgical_context"],
        "requested_dates": second_round["requested_dates"],
    })

    assert reading_calls == [
        {"occasion": "mass", "date": "2026-11-29"},
        {"occasion": "mass", "date": "2026-12-06"},
    ]
    assert second_round["liturgical_context"]["date"] == "2026-12-06"
    assert homily_calls[0]["date"] == "2026-12-06"
    assert homily_calls[0]["gospel"]["text"] == "SECOND SUNDAY"
    assert generation["homily_context"]["date"] == "2026-12-06"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("retry_date", "user_text"),
    [
        (None, "Mostrami le letture di due celebrazioni"),
        ("2026-12-03", "Mostrami le letture di due celebrazioni"),
        (None, "Confronta le letture del 2026-11-29 e del 2026-12-13"),
        ("2026-12-03", "Confronta le letture del 2026-11-29 e del 2026-12-13"),
    ],
)
async def test_ambiguous_reading_retry_prefers_the_unique_failed_date_after_another_success(
    monkeypatch, retry_date, user_text
):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch, "2026-12-03")
    first = _full_reading_context("2026-11-29", "FIRST CELEBRATION")
    requested = _full_reading_context("2026-12-13", "REQUESTED CELEBRATION")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            if len(calls) == 2:
                return {"status": "error", "date": args["date"], "error": "upstream unavailable"}
            data = first if args["date"] == "2026-11-29" else requested
            return {"status": "success", "date": args["date"], "occasion": "mass", "data": data["liturgical_data"]}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    user_message = HumanMessage(content=user_text)
    first_request = AIMessage(content="", tool_calls=[{
        "id": "first", "name": "get_liturgical_readings",
        "args": {"occasion": "mass", "date": "2026-11-29"},
    }])
    first_round = await graph.tools_node({"messages": [user_message, first_request]})
    second_request = AIMessage(content="", tool_calls=[{
        "id": "requested", "name": "get_liturgical_readings",
        "args": {"occasion": "mass", "date": "2026-12-13"},
    }])
    before_second = [user_message, first_request, *first_round["messages"]]
    second_round = await graph.tools_node({
        "messages": [*before_second, second_request],
        "liturgical_context": first_round["liturgical_context"],
        "requested_dates": first_round["requested_dates"],
        "failed_readings": first_round["failed_readings"],
    })
    retry_args = {"occasion": "mass"}
    if retry_date is not None:
        retry_args["date"] = retry_date
    retry_request = AIMessage(content="", tool_calls=[{
        "id": "retry", "name": "get_liturgical_readings", "args": retry_args,
    }])

    retry_round = await graph.tools_node({
        "messages": [*before_second, second_request, *second_round["messages"], retry_request],
        "liturgical_context": second_round["liturgical_context"],
        "requested_dates": second_round["requested_dates"],
        "failed_readings": second_round["failed_readings"],
    })

    assert calls == [
        {"occasion": "mass", "date": "2026-11-29"},
        {"occasion": "mass", "date": "2026-12-13"},
        {"occasion": "mass", "date": "2026-12-13"},
    ]
    assert retry_round["liturgical_context"]["date"] == "2026-12-13"
    assert retry_round["failed_readings"] == set()


@pytest.mark.asyncio
async def test_explicit_today_pins_all_batched_reading_calls(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch, "2026-12-03")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            data = _full_reading_context(args["date"], f"READINGS {args['date']}")
            return {"status": "success", "date": args["date"], "occasion": "mass", "data": data["liturgical_data"]}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    await graph.tools_node({
        "messages": [
            HumanMessage(content="Trova le letture di oggi"),
            AIMessage(content="", tool_calls=[
                {"id": "wrong-1", "name": "get_liturgical_readings", "args": {"date": "2026-12-06"}},
                {"id": "wrong-2", "name": "get_liturgical_readings", "args": {"date": "2026-12-13"}},
            ]),
        ],
    })

    assert calls == [{"date": "2026-12-03"}, {"date": "2026-12-03"}]


@pytest.mark.asyncio
async def test_matching_unambiguous_calendar_date_reaches_liturgy(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch, "2026-12-03")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            data = _full_reading_context(args["date"], "READINGS")
            return {"status": "success", "date": args["date"], "occasion": "mass", "data": data["liturgical_data"]}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    await graph.tools_node({
        "messages": [
            HumanMessage(content="Mostrami le letture del 3 dicembre 2026"),
            AIMessage(content="", tool_calls=[{
                "id": "today", "name": "get_liturgical_readings", "args": {"date": "2026-12-03"},
            }]),
        ],
    })

    assert calls == [{"date": "2026-12-03"}]


@pytest.mark.asyncio
async def test_today_and_tomorrow_reading_targets_remain_distinct_across_rounds(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch, "2026-12-03")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            data = _full_reading_context(args["date"], f"READINGS {args['date']}")
            return {"status": "success", "date": args["date"], "occasion": "mass", "data": data["liturgical_data"]}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    user_message = HumanMessage(content="Confronta le letture di oggi con quelle di domani")
    today_request = AIMessage(content="", tool_calls=[{
        "id": "today", "name": "get_liturgical_readings", "args": {"date": "2026-12-03"},
    }])
    today_round = await graph.tools_node({"messages": [user_message, today_request]})
    tomorrow_request = AIMessage(content="", tool_calls=[{
        "id": "tomorrow", "name": "get_liturgical_readings", "args": {"date": "2026-12-04"},
    }])
    await graph.tools_node({
        "messages": [user_message, today_request, *today_round["messages"], tomorrow_request],
        "liturgical_context": today_round["liturgical_context"],
        "requested_dates": today_round["requested_dates"],
    })

    assert calls == [{"date": "2026-12-03"}, {"date": "2026-12-04"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("third_date", ["2026-12-03", "2026-12-20"])
async def test_two_explicit_dates_reject_a_third_model_default_after_first_success(monkeypatch, third_date):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_core import graph

    _freeze_today(monkeypatch, "2026-12-03")
    first = _full_reading_context("2026-12-06", "REQUESTED FIRST")
    calls = []

    class Readings:
        async def ainvoke(self, args):
            calls.append(args)
            data = first if args["date"] == "2026-12-06" else _full_reading_context(args["date"], "UNREQUESTED")
            return {"status": "success", "date": args["date"], "occasion": "mass", "data": data["liturgical_data"]}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "get_liturgical_readings", Readings())
    user_message = HumanMessage(content="Confronta le letture del 2026-12-06 e del 2026-12-13")
    first_request = AIMessage(content="", tool_calls=[{
        "id": "first", "name": "get_liturgical_readings", "args": {"date": "2026-12-06"},
    }])
    first_round = await graph.tools_node({"messages": [user_message, first_request]})
    invalid_request = AIMessage(content="", tool_calls=[{
        "id": "third", "name": "get_liturgical_readings", "args": {"date": third_date},
    }])

    result = await graph.tools_node({
        "messages": [user_message, first_request, *first_round["messages"], invalid_request],
        "liturgical_context": first_round["liturgical_context"],
        "requested_dates": first_round["requested_dates"],
    })

    assert calls == [{"date": "2026-12-06"}]
    assert result["requested_dates"] == {"2026-12-06", "2026-12-13"}
    assert result["liturgical_context"]["date"] == "2026-12-06"
    assert "requested_readings_unavailable" in result["messages"][0].content

@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation,selection,expected",
    [
        ("refine_homily", None, [{"source": "manual", "locator": {"page": 2}}]),
        ("refine_homily", [], []),
        ("refine_homily", [{"source": "manual", "locator": {"page": 3}}],
         [{"source": "manual", "locator": {"page": 3}}]),
        ("generate_homily", None, None),
    ],
)
async def test_draft_reference_selection_has_generic_replace_semantics(monkeypatch, operation, selection, expected):
    import json
    from langchain_core.messages import AIMessage, HumanMessage
    from chat_core import graph

    selected = _full_reading_context("2026-12-06", "Gospel")
    previous = {**selected, "references": [{"source": "manual", "locator": {"page": 2}}]}
    calls = []

    class Tool:
        async def ainvoke(self, args):
            calls.append(args)
            return {"status": "success", "data": {"homily": {
                "occasion": "mass", "liturgical_date": "2026-12-06",
            }}}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, operation, Tool())
    args = {"occasion": "mass", "liturgical_data": json.dumps(selected["liturgical_data"])}
    if operation == "refine_homily":
        args["existing_draft"] = "previous draft"
    if selection is not None:
        args["references"] = selection

    result = await graph.tools_node({
        "messages": [
            HumanMessage(content="Prepare or revise the draft."),
            AIMessage(content="", tool_calls=[{"id": "test", "name": operation, "args": args}]),
        ],
        "liturgical_context": selected,
        "homily_context": previous,
    })
    assert len(calls) == 1
    assert calls[0].get("references") == expected
    assert result["homily_context"].get("references") == expected
    assert previous["references"] == [{"source": "manual", "locator": {"page": 2}}]


@pytest.mark.asyncio
async def test_malformed_reference_selection_does_not_invoke_tool(monkeypatch):
    import json
    from langchain_core.messages import AIMessage
    from chat_core import graph

    selected = _full_reading_context("2026-12-06", "Gospel")
    previous = {**selected, "references": [{"source": "manual", "locator": {"page": 2}}]}

    class Tool:
        async def ainvoke(self, args):
            pytest.fail("Malformed selection must not reach the specialist")

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "refine_homily", Tool())
    result = await graph.tools_node({
        "messages": [AIMessage(content="", tool_calls=[{
            "id": "test", "name": "refine_homily", "args": {
                "occasion": "mass", "liturgical_data": json.dumps(selected["liturgical_data"]),
                "existing_draft": "previous draft",
                "references": [{"source": "manual", "locator": {"page": {"$gt": 2}}}],
            },
        }])],
        "liturgical_context": selected,
        "homily_context": previous,
    })
    assert "invalid_request" in result["messages"][0].content
    assert result["homily_context"]["references"] == previous["references"]


@pytest.mark.parametrize("tool", [tools.generate_homily, tools.refine_homily])
def test_reference_selection_is_a_structured_tool_argument(tool):
    schema = tool.args_schema.model_json_schema()
    assert "references" in schema["properties"]
    assert "references" not in schema.get("required", [])
