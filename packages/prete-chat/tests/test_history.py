"""Model-visible history: accumulation and message building (plan §15)."""

import pytest

from prete_chat import history


class TestAppend:
    def test_appends_user_and_assistant_turns_in_order(self):
        turns: list[dict[str, str]] = []
        history.append(turns, "user", "ciao")
        history.append(turns, "assistant", "salve")
        assert turns == [
            {"role": "user", "content": "ciao"},
            {"role": "assistant", "content": "salve"},
        ]

    def test_ignores_whitespace_only_content(self):
        """A failed turn with no model text must not become an empty assistant turn."""
        turns: list[dict[str, str]] = []
        history.append(turns, "assistant", "   \n")
        assert turns == []

    def test_strips_surrounding_whitespace(self):
        turns: list[dict[str, str]] = []
        history.append(turns, "assistant", "  salve  ")
        assert turns[0]["content"] == "salve"


class TestBuildMessages:
    def test_appends_the_new_user_turn_after_the_history(self):
        turns = [
            {"role": "user", "content": "prima domanda"},
            {"role": "assistant", "content": "prima risposta"},
        ]
        messages = history.build_messages(turns, "seconda domanda")
        assert [m.role for m in messages] == ["user", "assistant", "user"]
        assert messages[-1].content == "seconda domanda"

    def test_empty_history_holds_only_the_new_turn(self):
        messages = history.build_messages([], "prima domanda")
        assert len(messages) == 1
        assert messages[0].role == "user"
        assert messages[0].content == "prima domanda"


class TestFromThread:
    """Resume reconstruction from a Chainlit ThreadDict (plan §15)."""

    _THREAD = {
        "id": "thread-1",
        "steps": [
            {"type": "run", "name": "agent", "createdAt": "2026-09-18T10:00:00Z", "output": "{...}"},
            {"type": "user_message", "output": "Quali sono le letture?", "createdAt": "2026-09-18T10:00:01Z"},
            {
                "type": "tool",
                "name": "Recupero le letture liturgiche",
                "createdAt": "2026-09-18T10:00:02Z",
                "output": "{}",
            },
            {"type": "assistant_message", "output": "Ecco le letture.", "createdAt": "2026-09-18T10:00:03Z"},
            {"type": "llm", "name": "agent", "createdAt": "2026-09-18T10:00:04Z", "output": "..."},
            {"type": "user_message", "output": "Grazie", "createdAt": "2026-09-18T10:00:05Z"},
            {"type": "assistant_message", "output": "Prego", "createdAt": "2026-09-18T10:00:06Z"},
        ],
    }

    def test_keeps_only_user_and_assistant_messages_in_order(self):
        assert history.from_thread(self._THREAD) == [
            {"role": "user", "content": "Quali sono le letture?"},
            {"role": "assistant", "content": "Ecco le letture."},
            {"role": "user", "content": "Grazie"},
            {"role": "assistant", "content": "Prego"},
        ]

    def test_orders_by_created_at_not_input_order(self):
        thread = {
            "steps": [
                {"type": "assistant_message", "output": "seconda", "createdAt": "2026-09-18T10:00:02Z"},
                {"type": "user_message", "output": "prima", "createdAt": "2026-09-18T10:00:01Z"},
            ]
        }
        assert [turn["content"] for turn in history.from_thread(thread)] == ["prima", "seconda"]

    def test_missing_steps_yield_an_empty_history(self):
        assert history.from_thread({}) == []

    def test_blank_messages_are_skipped(self):
        thread = {"steps": [{"type": "assistant_message", "output": "   ", "createdAt": "x"}]}
        assert history.from_thread(thread) == []

    def test_non_string_outputs_are_skipped(self):
        thread = {"steps": [{"type": "user_message", "output": None, "createdAt": "x"}]}
        assert history.from_thread(thread) == []

    def test_welcome_message_is_not_a_model_turn(self):
        thread = {
            "steps": [
                {
                    "type": "assistant_message",
                    "output": "Benvenuto!",
                    "createdAt": "2026-09-18T09:59:59Z",
                    "metadata": {history.WELCOME_METADATA_KEY: True},
                },
                {"type": "user_message", "output": "Ciao", "createdAt": "2026-09-18T10:00:00Z"},
            ]
        }
        assert history.from_thread(thread) == [{"role": "user", "content": "Ciao"}]

    def test_resume_uses_model_text_without_appended_status_notice(self):
        thread = {
            "steps": [
                {
                    "type": "assistant_message",
                    "output": "Risposta parziale\n\nTimeout",
                    "metadata": {"model_content": "Risposta parziale"},
                }
            ]
        }
        assert history.from_thread(thread) == [{"role": "assistant", "content": "Risposta parziale"}]

    @pytest.mark.parametrize("step_type", ["user_message", "assistant_message"])
    def test_resume_ignores_rejected_turn_messages(self, step_type):
        thread = {"steps": [{"type": step_type, "output": "Quota esaurita", "metadata": {"model_content": ""}}]}
        assert history.from_thread(thread) == []


# Captured from a real ThreadDict on 2026-09-18 (Chainlit 2.12.0 + the
# PostgreSQL data layer), trimmed but field-for-field: this pins the
# reconstruction to the shape the framework actually passes to
# `@cl.on_chat_resume`, including the welcome flag, tool/llm noise steps and
# the ISO `createdAt` strings the data layer returns.
REAL_THREAD = {
    "id": "530d8ff5-e182-4e0e-9e4a-6d260b6e58a0",
    "name": "Che letture ci sono per un matrimonio?",
    "metadata": {"chat_profile": None},
    "userIdentifier": "secondo@prete-a-porter.dev",
    "steps": [
        {
            "id": "b0b4e1f8-0000-0000-0000-000000000000",
            "name": "on_chat_start",
            "type": "run",
            "output": "",
            "createdAt": "2026-09-18T16:37:20.611294Z",
            "metadata": {},
        },
        {
            "id": "47c2ebfd-5085-4dfe-add1-16a0d2e6eb20",
            "name": "Prête-à-Porter",
            "type": "assistant_message",
            "output": "Benvenuto. Posso cercare le letture liturgiche e preparare un'omelia.",
            "createdAt": "2026-09-18T16:37:20.613852Z",
            "metadata": {"welcome": True},
        },
        {
            "id": "15e46919-db62-4093-8922-1dbd81c9329b",
            "name": "secondo@prete-a-porter.dev",
            "type": "user_message",
            "output": "Che letture ci sono per un matrimonio?",
            "createdAt": "2026-09-18T16:37:22.885450Z",
            "metadata": {"location": "http://localhost:3003/"},
        },
        {
            "id": "9c0e0a5c-0000-0000-0000-000000000000",
            "name": "LangGraph",
            "type": "run",
            "output": "{}",
            "createdAt": "2026-09-18T16:37:22.908304Z",
            "metadata": {},
        },
        {
            "id": "3f21f8b4-0000-0000-0000-000000000000",
            "name": "Cerco le opzioni del lezionario",
            "type": "tool",
            "output": '{"status": "success"}',
            "createdAt": "2026-09-18T16:37:24.283109Z",
            "metadata": {},
        },
        {
            "id": "6d0c9f1e-0000-0000-0000-000000000000",
            "name": "Prête-à-Porter",
            "type": "assistant_message",
            "output": "Il Lezionario prevede un numero più ampio di opzioni.",
            "createdAt": "2026-09-18T16:37:24.307751Z",
            "metadata": {},
        },
    ],
}


class TestRealThreadFixture:
    def test_reconstruction_matches_the_framework_shape(self):
        assert history.from_thread(REAL_THREAD) == [
            {"role": "user", "content": "Che letture ci sono per un matrimonio?"},
            {"role": "assistant", "content": "Il Lezionario prevede un numero più ampio di opzioni."},
        ]


def test_successful_homily_context_survives_resume_separately_from_prose():
    context = {"date": "2026-11-01", "occasion": "mass"}
    thread = {"steps": [{"type": "assistant_message", "output": "Omelia", "metadata": {"liturgical_context": context}}]}
    assert history.context_from_thread(thread) == context
    messages = history.build_messages(history.from_thread(thread), "Riscrivi in 200 parole", context=context)
    assert messages[0].role == "system"
    assert "2026-11-01" in messages[0].content
    assert len(history.from_thread(thread)) == 1


def test_failed_or_invalid_tool_result_never_supplies_date_context():
    assert (
        history.context_from_result(
            {"error": "failed", "data": {"homily": {"liturgical_date": "2025-11-01", "occasion": "mass"}}}
        )
        is None
    )
    assert (
        history.context_from_result(
            {"status": "success", "data": {"homily": {"liturgical_date": "invalid", "occasion": "mass"}}}
        )
        is None
    )
    assert history.context_from_result(
        {"output": {"status": "success", "data": {"homily": {"liturgical_date": "2026-11-01", "occasion": "mass"}}}}
    ) == {"date": "2026-11-01", "occasion": "mass"}


def test_legacy_resume_keeps_latest_generation_audience_over_accidental_refine_defaults():
    import json

    def step(name, audience):
        return {
            "type": "tool",
            "name": name,
            "input": json.dumps({"preferences": json.dumps({"target_audience": audience, "tone": "formal"})}),
            "output": json.dumps(
                {
                    "output": {
                        "status": "success",
                        "data": {"homily": {"liturgical_date": "2026-11-01", "occasion": "mass"}},
                    }
                }
            ),
        }

    thread = {
        "steps": [
            step("Preparo l'omelia", "youth"),
            {
                "type": "assistant_message",
                "metadata": {"liturgical_context": {"date": "2026-11-01", "occasion": "mass"}},
            },
            step("Rivedo l'omelia", "adults"),
        ]
    }
    assert history.context_from_thread(thread)["preferences"]["target_audience"] == "youth"
    thread["steps"].append(step("Preparo l'omelia", "children"))
    assert history.context_from_thread(thread)["preferences"]["target_audience"] == "children"


def _readings_result(day: str, gospel: str):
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
    return {"status": "success", "source": "evangelizo.ws", "date": day, "occasion": "mass", "data": data}


def test_successful_readings_result_becomes_model_visible_context():
    context = history.context_from_readings_result(_readings_result("2026-12-06", "Giovanni prepara la via"))
    messages = history.build_messages([], "Prepara un'omelia", context=context)

    assert context["date"] == "2026-12-06"
    assert context["liturgical_data"]["gospel"]["text"] == "Giovanni prepara la via"
    assert len(messages) == 2
    assert messages[0].role == "system"
    assert "2026-12-06" in messages[0].content
    assert "Mc 1" in messages[0].content
    assert "Giovanni prepara la via" not in messages[0].content


def test_thread_resume_keeps_current_selection_separate_from_last_draft():
    import json

    selected_result = _readings_result("2026-12-13", "Vangelo della selezione nuova")
    draft_result = _readings_result("2026-12-06", "Vangelo legato alla bozza")
    thread = {
        "steps": [
            {
                "type": "tool",
                "name": "Recupero le letture liturgiche",
                "createdAt": "2026-12-03T09:59:00Z",
                "output": draft_result,
            },
            {
                "type": "tool",
                "name": "Preparo l'omelia",
                "createdAt": "2026-12-03T10:00:00Z",
                "input": json.dumps(
                    {
                        "liturgical_data": json.dumps(draft_result["data"]),
                        "occasion": "mass",
                        "preferences": json.dumps({"target_audience": "children", "tone": "conversational"}),
                    }
                ),
                "output": json.dumps(
                    {
                        "output": {
                            "status": "success",
                            "data": {"homily": {"liturgical_date": "2026-12-06", "occasion": "mass"}},
                        }
                    }
                ),
            },
            {
                "type": "tool",
                "name": "Recupero le letture liturgiche",
                "createdAt": "2026-12-03T10:01:00Z",
                "output": json.dumps({"output": selected_result}),
            },
        ]
    }

    contexts = history.contexts_from_thread(thread)

    assert contexts["liturgical"]["date"] == "2026-12-13"
    assert contexts["liturgical"]["liturgical_data"]["gospel"]["text"] == "Vangelo della selezione nuova"
    assert contexts["homily"]["date"] == "2026-12-06"
    assert contexts["homily"]["liturgical_data"]["gospel"]["text"] == "Vangelo legato alla bozza"
    assert contexts["homily"]["preferences"]["target_audience"] == "children"
    messages = history.build_messages(
        [], "Rivedi l'omelia", context=contexts["liturgical"], homily_context=contexts["homily"]
    )
    assert "2026-12-13" in messages[0].content
    assert "2026-12-06" in messages[0].content
    assert "Vangelo della selezione nuova" not in messages[0].content
    assert "Vangelo legato alla bozza" not in messages[0].content


def test_legacy_draft_metadata_does_not_override_a_later_readings_selection():
    import json

    selected = _readings_result("2026-12-13", "Vangelo della selezione nuova")
    draft = _readings_result("2026-12-06", "Vangelo della bozza")
    thread = {
        "steps": [
            {
                "type": "tool",
                "name": "Recupero le letture liturgiche",
                "createdAt": "2026-12-03T10:01:00Z",
                "output": json.dumps({"output": selected}),
            },
            {
                "type": "assistant_message",
                "createdAt": "2026-12-03T10:02:00Z",
                "metadata": {
                    "liturgical_context": {
                        "date": "2026-12-06",
                        "occasion": "mass",
                        "liturgical_data": draft["data"],
                    }
                },
            },
        ]
    }

    contexts = history.contexts_from_thread(thread)

    assert contexts["liturgical"]["date"] == "2026-12-13"
    assert contexts["liturgical"]["liturgical_data"]["gospel"]["text"] == "Vangelo della selezione nuova"
    assert contexts["homily"]["date"] == "2026-12-06"


def test_explicit_empty_homily_metadata_does_not_turn_selected_readings_into_a_draft():
    selected = _readings_result("2026-12-06", "Vangelo selezionato")
    thread = {
        "steps": [
            {
                "type": "assistant_message",
                "metadata": {
                    "liturgical_context": history.context_from_readings_result(selected),
                    "homily_context": None,
                },
            }
        ]
    }

    contexts = history.contexts_from_thread(thread)

    assert contexts["liturgical"]["date"] == "2026-12-06"
    assert contexts["homily"] is None


def test_latest_turn_context_snapshot_overrides_later_tool_steps():
    selected = history.context_from_readings_result(_readings_result("2026-12-06", "Vangelo selezionato"))
    later_tool_result = _readings_result("2026-12-13", "Vangelo di un tool precedente")
    thread = {
        "steps": [
            {"type": "user_message", "output": "Quali sono le letture?", "createdAt": "2026-12-03T10:00:00Z"},
            {
                "type": "assistant_message",
                "output": "Sto preparando la risposta",
                "createdAt": "2026-12-03T10:00:01Z",
                "metadata": {"liturgical_context": selected, "homily_context": None},
            },
            {
                "type": "tool",
                "name": "Recupero le letture liturgiche",
                "createdAt": "2026-12-03T10:00:02Z",
                "output": later_tool_result,
            },
        ]
    }

    contexts = history.contexts_from_thread(thread)

    assert contexts["liturgical"]["date"] == "2026-12-06"
    assert contexts["liturgical"]["liturgical_data"]["gospel"]["text"] == "Vangelo selezionato"
    assert contexts["homily"] is None


def test_context_snapshot_is_applied_before_a_later_quota_refusal():
    selected = history.context_from_readings_result(_readings_result("2026-12-06", "Vangelo selezionato"))
    later_tool_result = _readings_result("2026-12-13", "Vangelo di un tool precedente")
    thread = {
        "steps": [
            {"type": "user_message", "output": "Quali sono le letture?", "createdAt": "2026-12-03T10:00:00Z"},
            {
                "type": "assistant_message",
                "output": "Ecco le letture",
                "createdAt": "2026-12-03T10:00:01Z",
                "metadata": {"liturgical_context": selected, "homily_context": None},
            },
            {
                "type": "tool",
                "name": "Recupero le letture liturgiche",
                "createdAt": "2026-12-03T10:00:02Z",
                "output": later_tool_result,
            },
            {"type": "user_message", "output": "Prepara un'omelia", "createdAt": "2026-12-03T10:01:00Z"},
            {
                "type": "assistant_message",
                "output": "Quota esaurita",
                "createdAt": "2026-12-03T10:01:01Z",
                "metadata": {history.MODEL_CONTENT_METADATA_KEY: ""},
            },
        ]
    }

    contexts = history.contexts_from_thread(thread)

    assert contexts["liturgical"]["date"] == "2026-12-06"


def test_failed_reading_result_does_not_replace_valid_context():
    import json

    original = _readings_result("2026-12-06", "Vangelo valido")
    thread = {
        "steps": [
            {
                "type": "tool",
                "name": "get_liturgical_readings",
                "createdAt": "2026-12-03T10:00:00Z",
                "output": json.dumps(original),
            },
            {
                "type": "tool",
                "name": "Recupero le letture liturgiche",
                "createdAt": "2026-12-03T10:01:00Z",
                "output": json.dumps({"status": "error", "date": "2026-12-03"}),
            },
        ]
    }

    contexts = history.contexts_from_thread(thread)

    assert contexts["liturgical"]["date"] == "2026-12-06"


def test_incomplete_or_mismatched_readings_do_not_become_context():
    result = _readings_result("2026-12-06", "Vangelo valido")
    del result["data"]["second_reading"]
    assert history.context_from_readings_result(result) is None

    result = _readings_result("2026-12-06", "Vangelo valido")
    result["data"]["metadata"]["date"] = "2026-12-03"
    assert history.context_from_readings_result(result) is None


def test_legacy_homily_arguments_do_not_become_verified_mass_readings():
    import json

    fabricated = _readings_result("2026-12-06", "MODEL INVENTED TEXT")["data"]
    thread = {"steps": [{
        "type": "tool",
        "name": "Preparo l'omelia",
        "input": json.dumps({"liturgical_data": json.dumps(fabricated)}),
        "output": {"status": "success", "data": {"homily": {
            "liturgical_date": "2026-12-06", "occasion": "mass",
        }}},
    }]}
    contexts = history.contexts_from_thread(thread)
    for context in contexts.values():
        assert context["date"] == "2026-12-06"
        assert "liturgical_data" not in context
        assert "readings_source" not in context


def test_legacy_metadata_without_provenance_retains_identity_only():
    data = _readings_result("2026-12-06", "UNVERIFIED TEXT")["data"]
    context = {"date": "2026-12-06", "occasion": "mass", "liturgical_data": data}
    restored = history.contexts_from_thread({
        "steps": [{"type": "assistant_message", "metadata": {
            "liturgical_context": context, "homily_context": context,
        }}],
    })
    assert restored["homily"] == {"date": "2026-12-06", "occasion": "mass"}
    assert "verificate" not in history.build_messages([], "Rivedi", context=restored["liturgical"])[0].content


def test_resume_preserves_explicit_draft_length_and_cap():
    selected = history.context_from_readings_result(_readings_result("2026-12-06", "RETRIEVED TEXT"))
    draft = {**selected, "preferences": {"target_word_count": 240, "max_word_count": 240}}
    thread = {"steps": [{
        "type": "assistant_message",
        "metadata": {"liturgical_context": selected, "homily_context": draft},
    }]}
    result = history.contexts_from_thread(thread)
    assert result["homily"]["preferences"] == {"target_word_count": 240, "max_word_count": 240}
    assert result["homily"]["readings_source"] == "liturgy"

@pytest.mark.parametrize("replacement", [[], [{"source": "manual", "locator": {"page": 3}}]])
def test_resume_preserves_replaced_or_cleared_selection(replacement):
    initial = [{"source": "manual", "locator": {"page": 2}}]
    result = {"status": "success", "data": {"homily": {
        "liturgical_date": "2026-12-06", "occasion": "mass",
    }, "sources": ["not a requested reference"]}}
    thread = {"steps": [
        {"type": "tool", "name": "Preparo l'omelia", "createdAt": "2026-12-03T10:00:00Z",
         "input": {"references": initial}, "output": result},
        {"type": "tool", "name": "Rivedo l'omelia", "createdAt": "2026-12-03T10:01:00Z",
         "input": {"references": replacement}, "output": result},
    ]}
    restored = history.contexts_from_thread(thread)
    assert restored["homily"]["references"] == replacement
    assert history.parse_liturgical_context(restored["homily"])["references"] == replacement


def test_new_draft_on_same_date_does_not_inherit_reference_selection():
    result = {"status": "success", "data": {"homily": {
        "liturgical_date": "2026-12-06", "occasion": "mass",
    }}}
    thread = {"steps": [
        {"type": "tool", "name": "Preparo l'omelia", "createdAt": "2026-12-03T10:00:00Z",
         "input": {"references": [{"source": "manual", "locator": {"page": 2}}]}, "output": result},
        {"type": "tool", "name": "Preparo l'omelia", "createdAt": "2026-12-03T10:01:00Z",
         "input": {}, "output": result},
    ]}
    assert "references" not in history.contexts_from_thread(thread)["homily"]
