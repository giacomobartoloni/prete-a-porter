"""Generation must use model output, preserve context and enforce bounded validation."""

import json

import pytest
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from homily_agent.generator import HomilyGenerator
from homily_agent.rag.retrieval import RetrievedDocument
from homily_agent.state import LiturgicalReading, UserPreferences


def readings():
    return LiturgicalReading(
        date="2026-11-01",
        first_reading={"reference": "Ap 7", "text": "UNA MOLTITUDINE DI OGNI NAZIONE", "type": "First"},
        gospel={"reference": "Mt 5", "text": "BEATI GLI OPERATORI DI PACE", "type": "Gospel"},
    )


def response(words=200, used=None):
    names = ["introduction", "reading_reflection", "practical_application", "conclusion"]
    return {
        **{key: {"title": key, "content": " ".join(["pace"] * (words // 4))} for key in names},
        "used_source_ids": used or [],
    }


class Model:
    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.requests = []

    async def ainvoke(self, messages):
        self.requests.append(messages)
        value = self.outputs[min(len(self.requests) - 1, len(self.outputs) - 1)]
        if isinstance(value, Exception):
            raise value
        return AIMessage(content=value if isinstance(value, (str, list)) else json.dumps(value))


class Corpus:
    def retrieve(self, query):
        return [
            RetrievedDocument(
                content="MISERICORDIA NELLA COMUNITA", source="CCC", score=0.9, metadata={"paragraph_num": 2447}
            )
        ]


@pytest.mark.asyncio
async def test_generation_uses_full_readings_preferences_and_selected_sources():
    llm = Model(response(200, ["S1", "invented", "S1"]))
    prefs = UserPreferences(
        target_audience="youth",
        target_word_count=200,
        instructions="Santi: un esempio concreto tra fratelli",
        themes=["pace"],
    )
    homily, sources = await HomilyGenerator(Corpus(), llm=llm).generate(readings(), "mass", prefs)
    request = json.loads(llm.requests[0][-1].content)
    assert request["readings"]["gospel"]["text"] == "BEATI GLI OPERATORI DI PACE"
    assert request["readings"]["first_reading"]["text"] == "UNA MOLTITUDINE DI OGNI NAZIONE"
    assert request["preferences"]["target_audience"] == "youth"
    assert request["preferences"]["instructions"] == "Santi: un esempio concreto tra fratelli"
    assert request["target_word_count"] == 200
    assert request["sources"][0]["content"] == "MISERICORDIA NELLA COMUNITA"
    assert homily.introduction.content == " ".join(["pace"] * 50)
    assert sources == ["CCC §2447"]


@pytest.mark.asyncio
async def test_revision_receives_complete_draft_and_explicit_instruction():
    llm = Model(response())
    draft = "Bozza originale: due amici a scuola, poi fanno pace."
    await HomilyGenerator(llm=llm).generate(
        readings(),
        "mass",
        UserPreferences(target_word_count=200, instructions="Sostituisci scuola con fratelli"),
        existing_draft=draft,
    )
    request = json.loads(llm.requests[0][-1].content)
    assert request["existing_draft"] == draft
    assert request["operation"] == "refine"
    assert request["preferences"]["instructions"] == "Sostituisci scuola con fratelli"


@pytest.mark.parametrize(
    "invalid", ["not json", response(20), response(200) | {"conclusion": {"title": "fine", "content": "  "}}]
)
@pytest.mark.asyncio
async def test_invalid_output_gets_only_one_corrective_attempt(invalid):
    llm = Model(invalid, response())
    homily, _ = await HomilyGenerator(llm=llm).generate(readings(), "mass", UserPreferences(target_word_count=200))
    assert homily.conclusion.content.strip()
    assert len(llm.requests) == 2
    assert "correction" in json.loads(llm.requests[1][-1].content)


@pytest.mark.asyncio
async def test_persistent_bad_output_fails_without_template_fallback():
    llm = Model("bad")
    with pytest.raises(ValueError, match="valid homily"):
        await HomilyGenerator(llm=llm).generate(readings(), "mass", UserPreferences(target_word_count=200))
    assert len(llm.requests) == 2


@pytest.mark.asyncio
async def test_provider_failure_does_not_retry_or_expose_details():
    llm = Model(RuntimeError("private-provider-token"))
    with pytest.raises(RuntimeError, match="model is unavailable") as error:
        await HomilyGenerator(llm=llm).generate(readings(), "mass", UserPreferences())
    assert "private-provider-token" not in str(error.value)
    assert len(llm.requests) == 1


@pytest.mark.parametrize(
    "response_metadata",
    [
        {"finish_reason": "length"},
        {"finish_reason": "max_tokens"},
        {"finish_reason": "MAX_TOKENS"},
        {"normalized_finish_reason": "length"},
        {"stop_reason": "max_tokens"},
    ],
)
@pytest.mark.asyncio
async def test_provider_finish_reason_length_is_reported_without_correction_retry(response_metadata):
    from homily_agent.errors import HomilyOutputLimitError

    class TruncatedModel(Model):
        async def ainvoke(self, messages):
            self.requests.append(messages)
            return AIMessage(
                content='{"introduction":',
                response_metadata=response_metadata,
            )

    llm = TruncatedModel()
    with pytest.raises(HomilyOutputLimitError):
        await HomilyGenerator(llm=llm).generate(
            readings(), "mass", UserPreferences(target_word_count=200)
        )
    assert len(llm.requests) == 1


@pytest.mark.asyncio
async def test_source_context_is_bounded():
    class LargeCorpus:
        def retrieve(self, query):
            return [RetrievedDocument("a" * 8000, f"source-{i}", 0.9, {}) for i in range(12)]

    llm = Model(response())
    await HomilyGenerator(LargeCorpus(), llm=llm).generate(readings(), "mass", UserPreferences(target_word_count=200))
    sources = json.loads(llm.requests[0][-1].content)["sources"]
    assert sum(len(s["content"]) for s in sources) <= 12000
    assert all(len(s["content"]) <= 2500 for s in sources)


@pytest.mark.asyncio
async def test_provider_text_blocks_and_json_fence_are_supported():
    text = "```json\n" + json.dumps(response()) + "\n```"
    llm = Model([{"type": "text", "text": text}])
    homily, _ = await HomilyGenerator(llm=llm).generate(readings(), "mass", UserPreferences(target_word_count=200))
    assert homily.conclusion.content.strip()


@pytest.mark.parametrize("count", [49, 3001, True])
def test_invalid_explicit_word_count_is_rejected(count):
    with pytest.raises(ValidationError):
        UserPreferences(target_word_count=count)


def test_oversized_instructions_are_rejected():
    with pytest.raises(ValidationError):
        UserPreferences(instructions="x" * 4001)


@pytest.mark.asyncio
async def test_fixture_mode_runs_real_generator_without_provider(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    homily, _ = await HomilyGenerator().generate(readings(), "mass", UserPreferences(target_word_count=200))
    contents = " ".join(
        getattr(homily, k).content
        for k in ["introduction", "reading_reflection", "practical_application", "conclusion"]
    )
    assert 170 <= len(contents.split()) <= 230
    assert "fixture" in contents.lower()


@pytest.mark.asyncio
async def test_compiled_graph_uses_native_async_provider():
    import asyncio
    import threading

    from homily_agent.graph import create_homily_graph
    from homily_agent.state import HomilyAgentState

    loop_thread = threading.get_ident()
    worker_threads = []

    class ObservedModel(Model):
        async def ainvoke(self, messages):
            worker_threads.append(threading.get_ident())
            return await super().ainvoke(messages)

    graph = create_homily_graph(generator=HomilyGenerator(llm=ObservedModel(response())))
    state = HomilyAgentState(liturgical_data=readings(), user_preferences=UserPreferences(target_word_count=200))
    output = await asyncio.wait_for(graph.ainvoke({"homily_state": state}), timeout=3)
    assert output["homily_state"].generated_homily is not None
    assert worker_threads == [loop_thread]


@pytest.mark.asyncio
async def test_fixture_handler_avoids_real_retrieval(monkeypatch):
    from homily_agent.main import HomilyAgentHandler

    monkeypatch.setenv("TEST_MODE", "true")
    handler = HomilyAgentHandler()
    result = await handler(
        "generate", {"liturgical_data": readings().model_dump(), "preferences": {"target_word_count": 200}}
    )
    assert handler.retrieval_service is None
    assert result["status"] == "success"
    assert "fixture" in result["data"]["homily"]["introduction"]["content"]


@pytest.mark.asyncio
async def test_model_runtime_limits_are_configurable_and_have_portable_default(monkeypatch):
    from homily_agent import generator

    observed = {}

    def factory(**kwargs):
        observed.update(kwargs)
        return Model(response())

    monkeypatch.delenv("TEST_MODE", raising=False)
    monkeypatch.delenv("HOMILY_MAX_OUTPUT_TOKENS", raising=False)
    monkeypatch.delenv("HOMILY_MODEL_TIMEOUT_SECONDS", raising=False)
    monkeypatch.setattr(generator, "create_llm", factory)
    await HomilyGenerator().generate(readings(), "mass", UserPreferences(target_word_count=200))
    assert observed == {"timeout": 45, "max_retries": 0, "max_tokens": 4096}
    monkeypatch.setenv("HOMILY_MAX_OUTPUT_TOKENS", "8192")
    monkeypatch.setenv("HOMILY_MODEL_TIMEOUT_SECONDS", "60")
    await HomilyGenerator().generate(readings(), "mass", UserPreferences(target_word_count=200))
    assert observed == {"timeout": 60, "max_retries": 0, "max_tokens": 8192}


@pytest.mark.asyncio
async def test_optional_reasoning_control_is_explicit_and_openai_only(monkeypatch):
    from homily_agent import generator

    monkeypatch.delenv("TEST_MODE", raising=False)
    monkeypatch.setenv("HOMILY_OPENAI_REASONING_EFFORT", "none")
    bound = []

    class OpenAIModel(Model):
        __module__ = "langchain_openai.chat_models.base"

        def bind(self, **kwargs):
            bound.append(kwargs)
            return self

    monkeypatch.setattr(generator, "create_llm", lambda **kwargs: OpenAIModel(response()))
    await HomilyGenerator().generate(readings(), "mass", UserPreferences(target_word_count=200))
    assert bound == [{"reasoning_effort": "none"}]
    monkeypatch.setattr(generator, "create_llm", lambda **kwargs: Model(response()))
    invalid = HomilyGenerator()
    for _ in range(2):
        with pytest.raises(ValueError, match="OpenAI-compatible"):
            await invalid.generate(readings(), "mass", UserPreferences(target_word_count=200))


@pytest.mark.asyncio
async def test_nontext_provider_payload_gets_a_bounded_correction():
    from types import SimpleNamespace

    class NontextModel(Model):
        async def ainvoke(self, messages):
            if not self.requests:
                self.requests.append(messages)
                return SimpleNamespace(content=None)
            return await super().ainvoke(messages)

    model = NontextModel(response())
    homily, _ = await HomilyGenerator(llm=model).generate(readings(), "mass", UserPreferences(target_word_count=200))
    assert homily.conclusion.content.strip()
    assert len(model.requests) == 2


@pytest.mark.asyncio
async def test_unconfigured_production_never_falls_back_to_fixture(monkeypatch):
    from prete_agent_support.llm import LLMNotConfiguredError

    for key in ["TEST_MODE", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY"]:
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(LLMNotConfiguredError):
        await HomilyGenerator().generate(readings(), "mass", UserPreferences(target_word_count=200))


@pytest.mark.parametrize("length,target", [("short", 650), ("medium", 1100), ("long", 1600)])
@pytest.mark.asyncio
async def test_legacy_length_selects_target_when_no_word_count_is_given(length, target):
    model = Model(response(target))
    homily, _ = await HomilyGenerator(llm=model).generate(readings(), "mass", UserPreferences(length=length))
    assert json.loads(model.requests[0][-1].content)["target_word_count"] == target
    assert homily.introduction.content.strip()


@pytest.mark.asyncio
async def test_blank_draft_is_rejected_before_model_call():
    model = Model(response())
    with pytest.raises(ValueError, match="blank"):
        await HomilyGenerator(llm=model).generate(
            readings(), "mass", UserPreferences(target_word_count=200), existing_draft="   "
        )
    assert model.requests == []


@pytest.mark.asyncio
async def test_second_oversized_draft_can_remove_only_complete_optional_sentences(caplog):
    import logging

    caplog.set_level(logging.INFO)
    draft = response(200, ["S1"])
    # 275 words: all practical narrative stays; optional sentences can be omitted.
    for key in draft:
        if key != "used_source_ids":
            draft[key]["content"] = " ".join(["pace"] * 35) + ". " + "Insieme " + " ".join(["insieme"] * 29) + "."
    draft["practical_application"]["content"] += (
        " Due fratelli litigano per un gioco e scelgono di ascoltarsi prima di chiedersi perdono sinceramente."
    )
    model = Model(draft)
    homily, sources = await HomilyGenerator(Corpus(), llm=model).generate(
        readings(), "mass", UserPreferences(target_word_count=200)
    )
    assert len(model.requests) == 2
    assert sources == []
    assert "rag_attribution_withheld reason=editorial_compression declared=1" in caplog.text
    assert homily.practical_application.content == draft["practical_application"]["content"]
    count = sum(len(getattr(homily, key).content.split()) for key in draft if key != "used_source_ids")
    assert 170 <= count <= 230
    assert all(getattr(homily, key).content.endswith(".") for key in draft if key != "used_source_ids")


@pytest.mark.asyncio
async def test_oversize_without_safe_sentence_boundaries_is_accepted_for_soft_target():
    model = Model(response(280))
    homily, _ = await HomilyGenerator(llm=model).generate(readings(), "mass", UserPreferences(target_word_count=200))
    assert len(model.requests) == 2
    from homily_agent.composition import length_warning
    assert length_warning(homily, UserPreferences(target_word_count=200)) == {
        "target_word_count": 200, "actual_word_count": 280,
    }


@pytest.mark.parametrize(
    "protected",
    [
        "«Prima frase. Seconda frase con molte parole importanti da mantenere. Ultima frase.»",
        "Mons. Rossi invita tutti i ragazzi a perdonarsi davvero.",
        "S. Paolo invita tutti i ragazzi a perdonarsi davvero.",
    ],
)
def test_sentence_fitting_never_removes_fragments_inside_quotes_or_abbreviations(protected):
    from homily_agent.composition import Draft, _fit_complete_sentences

    data = response(200)
    data["introduction"]["content"] = "Benvenuti tutti voi alla festa dei Santi. " + protected
    draft = Draft.model_validate(data)
    original = draft.introduction.content
    # A tight budget would remove the interior quote/abbreviation fragment.
    count = sum(len(getattr(draft, key).content.split()) for key in data if key != "used_source_ids")
    result = _fit_complete_sentences(draft, count - 1, count - 20)
    assert result.introduction.content == original


@pytest.mark.asyncio
async def test_optional_json_mode_is_bound_with_reasoning_and_rejects_other_providers(monkeypatch):
    from homily_agent import generator

    monkeypatch.delenv("TEST_MODE", raising=False)
    monkeypatch.setenv("HOMILY_OPENAI_JSON_MODE", "true")
    monkeypatch.setenv("HOMILY_OPENAI_REASONING_EFFORT", "none")
    observed = []

    class OpenAIModel(Model):
        __module__ = "langchain_openai.chat_models.base"

        def bind(self, **kwargs):
            observed.append(kwargs)
            return self

    monkeypatch.setattr(generator, "create_llm", lambda **kwargs: OpenAIModel(response()))
    await HomilyGenerator().generate(readings(), "mass", UserPreferences(target_word_count=200))
    assert observed == [{"reasoning_effort": "none", "response_format": {"type": "json_object"}}]
    monkeypatch.delenv("HOMILY_OPENAI_REASONING_EFFORT")
    monkeypatch.setattr(generator, "create_llm", lambda **kwargs: Model(response()))
    with pytest.raises(ValueError, match="OpenAI-compatible"):
        await HomilyGenerator().generate(readings(), "mass", UserPreferences(target_word_count=200))


@pytest.mark.asyncio
async def test_length_correction_edits_rejected_prose_without_repeating_original_draft():
    model = Model(response(280), response())
    prefs = UserPreferences(target_word_count=200, instructions="Sostituisci scuola con una lite tra fratelli")
    await HomilyGenerator(llm=model).generate(readings(), "mass", prefs, existing_draft="UNIQUE_ORIGINAL_DRAFT")
    corrective = "\n".join(message.content for message in model.requests[1])
    assert "UNIQUE_ORIGINAL_DRAFT" not in corrective
    assert "UNA MOLTITUDINE DI OGNI NAZIONE" not in corrective
    assert "lite tra fratelli" in corrective
    assert "pace" in corrective


@pytest.mark.asyncio
async def test_explicit_maximum_rejects_output_within_approximate_tolerance():
    model = Model(response(220), response(200))
    prefs = UserPreferences(target_word_count=200, max_word_count=200)
    homily, _ = await HomilyGenerator(llm=model).generate(readings(), "mass", prefs)
    assert len(model.requests) == 2
    assert sum(len(getattr(homily, key).content.split()) for key in (
        "introduction", "reading_reflection", "practical_application", "conclusion"
    )) == 200
    assert json.loads(model.requests[0][-1].content)["word_count_range"] == {"minimum": 170, "maximum": 200}
    assert json.loads(model.requests[1][-1].content)["maximum_total_words"] == 200


@pytest.mark.asyncio
async def test_hard_maximum_never_accepts_persistent_excess():
    model = Model(response(220))
    with pytest.raises(ValueError, match="valid homily"):
        await HomilyGenerator(llm=model).generate(
            readings(), "mass", UserPreferences(target_word_count=220, max_word_count=200)
        )
    assert len(model.requests) == 2
    assert json.loads(model.requests[0][-1].content)["target_word_count"] == 200


@pytest.mark.parametrize("count", [49, 3001, True, 100.5])
def test_invalid_hard_maximum_is_rejected(count):
    with pytest.raises(ValidationError):
        UserPreferences(max_word_count=count)


@pytest.mark.asyncio
async def test_valid_short_draft_survives_invalid_correction():
    from homily_agent.composition import length_warning

    prefs = UserPreferences(target_word_count=1800)
    model = Model(response(1408), "not json")
    homily, _ = await HomilyGenerator(llm=model).generate(readings(), "mass", prefs)
    assert len(model.requests) == 2
    assert length_warning(homily, prefs) == {"target_word_count": 1800, "actual_word_count": 1408}


@pytest.mark.asyncio
async def test_best_valid_draft_respects_cap_even_if_correction_exceeds_it():
    from homily_agent.composition import length_warning

    prefs = UserPreferences(target_word_count=200, max_word_count=200)
    model = Model(response(140), response(220))
    homily, _ = await HomilyGenerator(llm=model).generate(readings(), "mass", prefs)
    assert len(model.requests) == 2
    assert length_warning(homily, prefs) == {"target_word_count": 200, "actual_word_count": 140}


@pytest.mark.asyncio
async def test_closer_draft_is_retained_when_both_miss_soft_target():
    from homily_agent.composition import length_warning

    prefs = UserPreferences(target_word_count=200)
    model = Model(response(160), response(120))
    homily, _ = await HomilyGenerator(llm=model).generate(readings(), "mass", prefs)
    assert len(model.requests) == 2
    assert length_warning(homily, prefs)["actual_word_count"] == 160


@pytest.mark.asyncio
async def test_exact_evidence_has_priority_and_survives_semantic_failure():
    from homily_agent.rag.retrieval import MetadataFilter

    class CanonicalCorpus:
        def lookup(self, filters, *, limit):
            assert MetadataFilter("abbreviation", "eq", "Lc") in filters
            assert MetadataFilter("verse_end", "gte", 11) in filters
            assert limit == 32
            return [
                RetrievedDocument("first", "Bible", None, {
                    "source": "Bible", "abbreviation": "Lc", "chapter": 15, "verse_start": 1, "verse_end": 17,
                }, "a"),
                RetrievedDocument("second", "Bible", None, {
                    "source": "Bible", "abbreviation": "Lc", "chapter": 15, "verse_start": 16, "verse_end": 32,
                }, "b"),
            ]

        def retrieve(self, query):
            raise RuntimeError("private query must not leak")

    llm = Model(response(200, ["S1", "S2", "unknown"]))
    prefs = UserPreferences(target_word_count=200, parables=["Figlio prodigo (Lc 15,11-32)"])
    _, sources = await HomilyGenerator(CanonicalCorpus(), llm=llm).generate(readings(), "mass", prefs)
    supplied = json.loads(llm.requests[0][-1].content)["sources"]
    assert [source["content"] for source in supplied] == ["first", "second"]
    assert sources == ["Bible Lc 15,1-17", "Bible Lc 15,16-32"]


@pytest.mark.asyncio
async def test_canonical_source_is_not_duplicated_or_silently_truncated():
    small = RetrievedDocument("complete body", "CCC", None, {"source": "CCC", "paragraph_num": 263}, "ccc_263")
    large = RetrievedDocument("x" * 2501, "CCC", None, {"source": "CCC", "paragraph_num": 264}, "ccc_264")

    class CorpusWithOverlap:
        def lookup(self, filters, *, limit):
            return [small]

        def retrieve(self, query):
            return [small, large]

    llm = Model(response(200, ["S1", "S2"]))
    _, sources = await HomilyGenerator(CorpusWithOverlap(), llm=llm).generate(
        readings(), "mass", UserPreferences(target_word_count=200, themes=["CCC 263"])
    )
    supplied = json.loads(llm.requests[0][-1].content)["sources"]
    assert supplied == [{"id": "S1", "source": "CCC §263", "content": "complete body"}]
    assert sources == ["CCC §263"]


@pytest.mark.asyncio
async def test_lookup_failure_does_not_remove_semantic_fallback():
    class UnavailableLookup(Corpus):
        def lookup(self, filters, *, limit):
            raise RuntimeError("unavailable")

    llm = Model(response(200, ["S1"]))
    _, sources = await HomilyGenerator(UnavailableLookup(), llm=llm).generate(
        readings(), "mass", UserPreferences(target_word_count=200, themes=["CCC 263"])
    )
    assert sources == ["CCC §2447"]


@pytest.mark.asyncio
async def test_lookup_overflow_does_not_remove_semantic_fallback():
    from homily_agent.rag.retrieval import LookupLimitExceeded

    class OverflowingLookup(Corpus):
        def lookup(self, filters, *, limit):
            raise LookupLimitExceeded("overflow")

    llm = Model(response(200, ["S1"]))
    _, sources = await HomilyGenerator(OverflowingLookup(), llm=llm).generate(
        readings(), "mass", UserPreferences(target_word_count=200, themes=["CCC 263"])
    )
    assert sources == ["CCC §2447"]


@pytest.mark.asyncio
async def test_length_correction_receives_actual_sources_and_does_not_copy_unknown_ids(caplog):
    import logging

    caplog.set_level(logging.INFO)
    model = Model(response(280, ["S1", "PRIVATE_FAKE_ID"]), response(200, ["S1", "S1", "PRIVATE_FAKE_ID"]))
    _, sources = await HomilyGenerator(Corpus(), llm=model).generate(
        readings(), "mass", UserPreferences(target_word_count=200, themes=["PRIVATE_THEME"])
    )
    payload = json.loads(model.requests[1][1].content)
    assert payload["operation"] == "correct_length"
    assert payload["sources"] == json.loads(model.requests[0][-1].content)["sources"]
    assert "used_source_ids" not in payload["draft"]
    assert sources == ["CCC §2447"]
    assert "rag_attribution supplied=1 declared=3 valid_unique=1 invalid=1 duplicates=1 returned_labels=1" in caplog.text
    assert "PRIVATE_THEME" not in caplog.text
    assert "PRIVATE_FAKE_ID" not in caplog.text
    assert "MISERICORDIA NELLA COMUNITA" not in caplog.text


@pytest.mark.asyncio
async def test_context_log_distinguishes_lookup_from_supplied_coverage(caplog):
    import logging

    caplog.set_level(logging.INFO)
    metadata = {"source": "Bible", "abbreviation": "Lc", "chapter": 15, "verse_start": 11, "verse_end": 32}

    class OversizedCorpus:
        def lookup(self, filters, *, limit):
            return [RetrievedDocument("x" * 2501, "Bible", None, metadata, "a")]

        def retrieve(self, query):
            return []

    model = Model(response())
    _, sources = await HomilyGenerator(OversizedCorpus(), llm=model).generate(
        readings(), "mass", UserPreferences(target_word_count=200, parables=["Lc 15,11-32"])
    )
    assert sources == []
    assert "lookup_complete=1" in caplog.text
    assert "supplied_complete=0" in caplog.text
    assert "supplied_not_found=1" in caplog.text
    assert "budget_skipped=1" in caplog.text


@pytest.mark.asyncio
async def test_disabled_retrieval_is_distinct_from_empty(caplog):
    import logging

    caplog.set_level(logging.INFO)
    await HomilyGenerator(llm=Model(response())).generate(readings(), "mass", UserPreferences(target_word_count=200))
    assert "rag_context status=disabled" in caplog.text


@pytest.mark.asyncio
async def test_context_log_distinguishes_overflow_from_missing_reference(caplog):
    import logging

    from homily_agent.rag.retrieval import LookupLimitExceeded

    caplog.set_level(logging.INFO)

    class OverflowingCorpus:
        def lookup(self, filters, *, limit):
            raise LookupLimitExceeded("private metadata must not leak")

        def retrieve(self, query):
            return []

    model = Model(response())
    _, sources = await HomilyGenerator(OverflowingCorpus(), llm=model).generate(
        readings(), "mass", UserPreferences(target_word_count=200, parables=["Lc 15,11-32"])
    )
    assert sources == []
    assert "rag_context status=unavailable" in caplog.text
    assert "lookup_overflow=1" in caplog.text
    assert "lookup_not_found=0" in caplog.text
    assert "private metadata must not leak" not in caplog.text


@pytest.mark.asyncio
async def test_no_sentence_compression_retains_structurally_valid_attribution():
    model = Model(response(280, ["S1"]))
    _, sources = await HomilyGenerator(Corpus(), llm=model).generate(
        readings(), "mass", UserPreferences(target_word_count=200)
    )
    assert len(model.requests) == 2
    assert sources == ["CCC §2447"]


@pytest.mark.parametrize(
    "draft,parables,themes,instructions,bible,paragraphs,declared",
    [
        pytest.param(
            None,
            ["Lc 15,11-32"],
            ["ritorno a Dio", "preghiera di conversione", "Avvento come cammino di ritorno"],
            "Omelia per la Messa di domenica 6 dicembre 2026 (II domenica di Avvento, anno B), "
            "rivolta ai ragazzi, di circa 300 parole. Sviluppare il tema del ritorno a Dio attraverso "
            "la preghiera. Utilizzare come parabola Lc 15,11-32 (il figlio prodigo) e come fonte "
            "teologica il CCC §2629 (la preghiera come ritorno a Dio, preghiera di conversione).",
            True, (2629,), ("S1", "S2", "S3"),
            id="generation-instructions",
        ),
        pytest.param(
            "Bozza precedente",
            None,
            None,
            "Riscrivi l'omelia per domenica 6 dicembre 2026 (II domenica di Avvento, anno B), "
            "rivolta ai ragazzi, di circa 300 parole, rendendola più coinvolgente. Mantieni il tono "
            "conversazionale e i destinatari (ragazzi). Usa un esempio concreto ambientato a scuola. "
            "Mantieni entrambe le fonti precedenti: la parabola del figlio prodigo (Lc 15,11-32) "
            "e la fonte teologica CCC §2629. Sviluppa il tema del ritorno a Dio attraverso la preghiera.",
            True, (2629,), ("S1", "S2", "S3"),
            id="refinement-instructions",
        ),
        pytest.param(
            "Bozza precedente", ["Lc 15,11-32"], [],
            "Elimina il riferimento al CCC §2629.",
            True, (2629,), ("S1", "S2"),
            id="removed-mention-is-only-a-candidate",
        ),
        pytest.param(
            "Bozza precedente", ["Lc 15,11-32"], ["CCC §2631"],
            "Sostituisci CCC §2629 con CCC §2631.",
            True, (2631, 2629), ("S1", "S2", "S3"),
            id="replacement-prefers-structured-locator",
        ),
        pytest.param(
            "Bozza precedente", ["Lc 15,11-32"], ["CCC §2629"],
            "Rendi il testo più semplice.",
            True, (2629,), ("S1", "S2", "S3"),
            id="structured-retention",
        ),
        pytest.param(
            "Bozza precedente: Lc 15,11-32 e CCC §2629.", None, None,
            "Rendi il testo più semplice.",
            False, (), (),
            id="no-implicit-draft-scan",
        ),
    ],
)
@pytest.mark.asyncio
async def test_instruction_reference_candidates_in_generation_and_revision(
    draft, parables, themes, instructions, bible, paragraphs, declared,
):
    from homily_agent.rag.retrieval import MetadataFilter

    lookup_calls = []

    class CanonicalCorpus:
        def lookup(self, filters, *, limit):
            lookup_calls.append((filters, limit))
            if MetadataFilter("source", "eq", "Bible") in filters:
                return [
                    RetrievedDocument("first", "Bible", None, {
                        "source": "Bible", "abbreviation": "Lc", "chapter": 15,
                        "verse_start": 1, "verse_end": 17,
                    }, "a"),
                    RetrievedDocument("second", "Bible", None, {
                        "source": "Bible", "abbreviation": "Lc", "chapter": 15,
                        "verse_start": 16, "verse_end": 32,
                    }, "b"),
                ]
            for paragraph in (2629, 2631):
                if MetadataFilter("paragraph_num", "eq", paragraph) in filters:
                    return [RetrievedDocument(
                        f"paragraph {paragraph}", "CCC", None,
                        {"source": "CCC", "paragraph_num": paragraph}, f"ccc_{paragraph}",
                    )]
            return []

        def retrieve(self, query):
            return []

    # The fixture selects only relevant candidate IDs. This tests the wiring
    # and attribution boundary, not a real model's compliance with exclusions.
    model = Model(response(300, list(declared)))
    _, sources = await HomilyGenerator(CanonicalCorpus(), llm=model).generate(
        readings(), "mass", UserPreferences(
            target_audience="children", tone="conversational", target_word_count=300,
            parables=parables, themes=themes, instructions=instructions,
        ), existing_draft=draft,
    )
    request = json.loads(model.requests[0][-1].content)
    labels = ["Bible Lc 15,1-17", "Bible Lc 15,16-32"] if bible else []
    labels.extend(f"CCC §{paragraph}" for paragraph in paragraphs)
    assert [source["source"] for source in request["sources"]] == labels

    expected_calls = []
    if bible:
        expected_calls.append(([
            MetadataFilter("source", "eq", "Bible"),
            MetadataFilter("abbreviation", "eq", "Lc"),
            MetadataFilter("chapter", "eq", 15),
            MetadataFilter("verse_start", "lte", 32),
            MetadataFilter("verse_end", "gte", 11),
        ], 32))
    expected_calls.extend(([
        MetadataFilter("source", "eq", "CCC"),
        MetadataFilter("paragraph_num", "eq", paragraph),
    ], 5) for paragraph in paragraphs)
    assert lookup_calls == expected_calls
    assert sources == [source["source"] for source in request["sources"] if source["id"] in declared]
    assert request["preferences"]["instructions"] == instructions
    assert request["operation"] == ("refine" if draft is not None else "generate")
    assert request["existing_draft"] == draft
    assert len(model.requests) == 1
