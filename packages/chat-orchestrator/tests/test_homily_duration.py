"""Clear homily length requests become bounded word targets."""

import json

import pytest

from chat_orchestrator import tools


@pytest.mark.parametrize(
    "instructions,expected",
    [
        ("Un'omelia per bambini di 15 minuti", 1800),
        ("A 12 minute homily for children", 1440),
        ("Omelia di 15 minuti, massimo 1.400 parole", 1400),
        ("Omelia per bambini di 15 minuti, massimo 1.400 parole", 1400),
        ("Omelia di 15 minuti, 900 words", 900),
        ("Concludi con una preghiera di 100 parole", 1100),
        ("Omelia di 15 minuti, concludi con una preghiera di massimo 100 parole", 1800),
        ("Omelia con una pausa di 2 minuti", 1100),
        ("Scrivi un'omelia di 7,5 minuti", 900),
    ],
)
def test_duration_or_explicit_global_word_count_sets_target(instructions, expected):
    result = tools._apply_spoken_duration(
        {"target_word_count": 1100, "instructions": instructions, "target_audience": "children"}
    )

    assert result["target_word_count"] == expected
    assert result["target_audience"] == "children"


def test_length_is_unchanged_without_a_clear_global_constraint():
    result = tools._apply_spoken_duration({"length": "medium", "instructions": "Parla della speranza"})

    assert "target_word_count" not in result


@pytest.mark.asyncio
async def test_current_user_duration_overrides_model_instructions(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_orchestrator import graph

    observed = []

    class Generation:
        async def ainvoke(self, args):
            observed.append(json.loads(args["preferences"]))
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "generate_homily", Generation())
    state = {
        "messages": [
            HumanMessage(content="Un'omelia per bambini di 15 minuti con un palloncino"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "generate",
                        "name": "generate_homily",
                        "args": {
                            "liturgical_data": "{}",
                            "occasion": "mass",
                            "preferences": json.dumps(
                                {"target_word_count": 1100, "instructions": "Omelia per bambini di 12 minuti"}
                            ),
                        },
                    }
                ],
            ),
        ]
    }

    await graph.tools_node(state)

    assert observed[0]["target_word_count"] == 1800
    assert observed[0]["instructions"] == "Omelia per bambini di 12 minuti"


@pytest.mark.asyncio
async def test_refinement_subpart_word_count_does_not_replace_existing_homily_target(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage

    from chat_orchestrator import graph

    observed = []

    class Refinement:
        async def ainvoke(self, args):
            observed.append(json.loads(args["preferences"]))
            return {"status": "success"}

    monkeypatch.setitem(graph.TOOLS_REGISTRY, "refine_homily", Refinement())
    state = {
        "messages": [
            HumanMessage(content="Chiudi con una preghiera di 100 parole"),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "refine",
                        "name": "refine_homily",
                        "args": {
                            "liturgical_data": '{"date":"2026-12-06","occasion":"mass"}',
                            "occasion": "mass",
                            "existing_draft": "Bozza precedente",
                            "preferences": json.dumps(
                                {"target_word_count": 1100, "instructions": "Omelia per bambini di 12 minuti"}
                            ),
                        },
                    }
                ],
            ),
        ]
    }

    await graph.tools_node(state)

    assert observed[0]["target_word_count"] == 1100


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Omelia di 15 minuti, massimo 1.400 parole", {"target_word_count": 1400, "max_word_count": 1400}),
        ("Omelia di 900 parole", {"target_word_count": 900}),
        ("Riscrivi questa omelia mantenendo il palloncino e la parabola, ma senza superare 900 parole.",
         {"target_word_count": 900, "max_word_count": 900}),
        ("Non superare 900 parole", {"target_word_count": 900, "max_word_count": 900}),
        ("Omelia di 15 minuti, preghiera senza superare 100 parole", {"target_word_count": 1800}),
        ("Omelia di 900 parole, massimo 1.000 parole", {"target_word_count": 900, "max_word_count": 1000}),
        ("Omelia di 15 minuti, massimo 10 parole", {"max_word_count": 10}),
        ("Omelia di 2 minuti", {"target_word_count": 240}),
        ("Omelia di 15 minuti, preghiera di massimo 100 parole", {"target_word_count": 1800}),
        ("Omelia di massimo 200 parole con una breve introduzione",
         {"target_word_count": 200, "max_word_count": 200}),
        ("Scrivi un'omelia di 900 parole con una citazione di massimo 50 parole",
         {"target_word_count": 900}),
        ("Usa al massimo 80 parole per l'introduzione", {}),
        ("Scrivi una omelia di 900 parole con un esempio di massimo 100 parole",
         {"target_word_count": 900}),
        ("Scrivi una omelia di 900 parole con un esempio concreto di massimo 100 parole",
         {"target_word_count": 900}),
        ("Inserisci una citazione di 50 parole e scrivi una omelia di massimo 200 parole",
         {"target_word_count": 200, "max_word_count": 200}),
        ("Omelia di massimo 900 parole e usa al massimo 80 parole per l'introduzione",
         {"target_word_count": 900, "max_word_count": 900}),
        ("Per la conclusione usa al massimo 80 parole", {}),
        ("Per l'omelia usa al massimo 80 parole nella conclusione", {}),
        ("Scrivi un'omelia di massimo 900 parole e dedica massimo 80 parole alla conclusione",
         {"target_word_count": 900, "max_word_count": 900}),
        ("L'omelia deve avere massimo 900 parole e la conclusione massimo 80 parole in totale",
         {"target_word_count": 900, "max_word_count": 900}),
        ("Scrivi un'omelia di 900 parole e usa al massimo 80 parole in totale per la conclusione",
         {"target_word_count": 900}),
        ("Scrivi un'omelia di massimo 900 parole e dedica massimo 80 parole all'introduzione",
         {"target_word_count": 900, "max_word_count": 900}),
        ("Scrivi un'omelia di massimo 900 parole e dedica massimo 80 parole totali per la conclusione",
         {"target_word_count": 900, "max_word_count": 900}),
        ("Scrivi un'omelia di massimo 900 parole e dedica al massimo 80 parole alla sola conclusione",
         {"target_word_count": 900, "max_word_count": 900}),
        ("Scrivi un'omelia di 900 parole con una conclusione breve e incisiva di massimo 80 parole",
         {"target_word_count": 900}),
        ("Usa al massimo 80 parole soltanto per la conclusione", {}),
        ("Usa al massimo 80 parole nell'introduzione", {}),
        ("Scrivi un'omelia di massimo 900 parole e usa la parabola come esempio per l'introduzione",
         {"target_word_count": 900, "max_word_count": 900}),
        ("Riscrivi questa omelia mantenendo la parabola senza superare 900 parole in totale",
         {"target_word_count": 900, "max_word_count": 900}),
        ("Riscrivi questa omelia mantenendo la parabola senza superare 900 parole",
         {"target_word_count": 900, "max_word_count": 900}),
    ],
)
def test_maximum_is_distinct_from_approximate_target(text, expected):
    assert tools._apply_spoken_duration({}, source_text=text) == expected
