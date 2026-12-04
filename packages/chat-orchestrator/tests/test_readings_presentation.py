"""Deterministic final body and real graph delivery without a second model call."""

from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from chat_orchestrator import graph
from chat_orchestrator.application import ChatMessage, is_visible_token, run_chat, stream_chat
from chat_orchestrator.readings_presentation import direct_presentation, format_readings

TITLE = "Solennità del Natale del Signore (Messa della notte)"
DAY = "2026-12-24"
DATA = {
    "date": DAY, "occasion": "mass", "source": "evangelizo.ws",
    "metadata": {"date": DAY, "occasion": "mass", "liturgical_title": TITLE},
    "first_reading": {"reference": "Is 9,1-6", "text": "Testo integrale prima lettura.", "type": "First"},
    "psalm": {"reference": "Sal 95", "text": "Testo integrale salmo.", "type": "Psalm"},
    "second_reading": {"reference": "Tt 2,11-14", "text": "Testo integrale seconda lettura.", "type": "Second"},
    "alleluia_verse": None,
    "gospel": {"reference": "Lc 2,1-14", "text": "Testo integrale vangelo.", "type": "Gospel"},
}
RESULT = {"status": "success", "source": "web", "data": DATA}


def reading_call(mode="full_it", **args):
    return {"name": "get_liturgical_readings", "id": "read-1",
            "args": {"occasion": "mass", "date": DAY, "presentation": mode, **args}}


def test_full_render_is_identical_for_web_and_cache():
    cached = {**RESULT, "source": "cache"}
    assert format_readings(RESULT, "full_it") == format_readings(cached, "full_it")
    result = format_readings(RESULT, "full_it")
    assert r"Solennità del Natale del Signore \(Messa della notte\)" in result
    assert "Fonte: evangelizo\\.ws" in result
    assert "Vigilia" not in result
    assert "..." not in result
    assert result.index("Prima lettura") < result.index("Salmo responsoriale") < result.index("Seconda lettura") < result.index("Vangelo")
    assert all(r["text"].rstrip(".") in result for r in DATA.values() if isinstance(r, dict) and "text" in r)


def test_missing_title_and_optional_readings_are_not_invented():
    payload = deepcopy(RESULT)
    payload["data"]["metadata"].pop("liturgical_title")
    payload["data"]["second_reading"] = None
    result = format_readings(payload, "full_en")
    assert "Available readings for 2026-12-24" in result
    assert "The celebration title is unavailable in the retrieved data." in result
    assert "Second reading" not in result
    assert TITLE not in result


def test_source_markup_is_escaped_without_model_rewriting():
    payload = deepcopy(RESULT)
    payload["data"]["gospel"]["text"] = "<script> & [link](https://example.test) *test*"
    answer = format_readings(payload, "full_it")
    assert "<script>" not in answer and "&lt;script&gt;" in answer
    assert "\\[link\\]" in answer and "\\*test\\*" in answer


@pytest.mark.parametrize("payload", [
    {"status": "error", "error": "secret upstream detail"},
    {"status": "success", "data": {"date": DAY, "occasion": "mass"}},
])
def test_failure_never_renders_partial_or_raw_upstream_error(payload):
    assert format_readings(payload, "full_it") == "Non è stato possibile recuperare letture complete per la richiesta."


@pytest.mark.parametrize("case", ["context", "ritual", "multiple_dates", "mixed_batch", "prior_readings", "wrong_id"])
def test_direct_route_is_narrow(case):
    call = reading_call()
    messages = [HumanMessage(content="Leggi")]
    dates = {DAY}
    if case == "context":
        call = reading_call("context")
    elif case == "ritual":
        call = reading_call(occasion="marriage")
    elif case == "multiple_dates":
        dates.add("2026-12-25")
    elif case == "prior_readings":
        messages.append(ToolMessage(content=str(RESULT), name="get_liturgical_readings", tool_call_id="previous"))
    calls = [call]
    if case == "mixed_batch":
        calls.append({"name": "generate_homily", "args": {}, "id": "other"})
    messages.extend([AIMessage(content="", tool_calls=calls),
                     ToolMessage(content=str(RESULT), name=call["name"], tool_call_id="wrong" if case == "wrong_id" else call["id"])])
    assert direct_presentation(messages, dates) is None


class ScriptedModel:
    def __init__(self, mode):
        self.mode = mode
        self.calls = 0

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.calls += 1
        if self.calls == 1:
            return AIMessage(content="", tool_calls=[reading_call(self.mode)])
        if self.mode == "context":
            return AIMessage(content="Commento alle letture.")
        raise AssertionError("A direct presentation must not call the model again")


@pytest.fixture(autouse=True)
def reset_graph():
    graph.reset_graph()
    yield
    graph.reset_graph()


def setup_lookup(monkeypatch, mode, result=RESULT):
    model = ScriptedModel(mode)
    monkeypatch.setattr(graph, "get_llm", lambda: model)
    lookup = AsyncMock()
    lookup.ainvoke.return_value = deepcopy(result)
    monkeypatch.setattr(graph, "TOOLS_REGISTRY", {**graph.TOOLS_REGISTRY,
                        "get_liturgical_readings": lookup})
    return model, lookup


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["full_it", "full_en"])
@pytest.mark.parametrize("delivery", ["buffered", "stream", "stream_with_state"])
async def test_real_graph_delivers_direct_body_once(monkeypatch, mode, delivery):
    model, lookup = setup_lookup(monkeypatch, mode)
    messages = [ChatMessage(role="user", content=f"Recupera le letture del {DAY}")]
    states = []
    if delivery == "buffered":
        reply = await run_chat(messages)
    else:
        visible = []
        kwargs = {"on_state_update": states.append} if delivery == "stream_with_state" else {}
        async for chunk, metadata in stream_chat(messages, **kwargs):
            if is_visible_token(chunk, metadata):
                visible.append(chunk.content)
        assert len(visible) == 1
        reply = "".join(visible)
    assert reply == format_readings(RESULT, mode)
    assert model.calls == 1
    lookup.ainvoke.assert_awaited_once()
    if states:
        assert states[-1]["liturgical_context"]["liturgical_data"]["gospel"]["text"] == DATA["gospel"]["text"]


@pytest.mark.asyncio
async def test_context_lookup_continues_to_model(monkeypatch):
    model, lookup = setup_lookup(monkeypatch, "context")
    reply = await run_chat([ChatMessage(role="user", content=f"Commenta le letture del {DAY}")])
    assert reply == "Commento alle letture."
    assert model.calls == 2
    lookup.ainvoke.assert_awaited_once()


@pytest.mark.asyncio
async def test_direct_lookup_error_stops_without_a_model_rewrite(monkeypatch):
    error = {"status": "error", "error": "upstream unavailable"}
    model, _ = setup_lookup(monkeypatch, "full_it", error)
    reply = await run_chat([ChatMessage(role="user", content=f"Recupera le letture del {DAY}")])
    assert reply == format_readings(error, "full_it")
    assert model.calls == 1


@pytest.mark.asyncio
async def test_presentation_hint_stays_local_to_the_supervisor(monkeypatch):
    from chat_orchestrator import tools

    request = AsyncMock(return_value=deepcopy(RESULT))
    monkeypatch.setattr(tools, "request_liturgical_data", request)
    result = await tools.get_liturgical_readings.ainvoke(
        {"occasion": "mass", "date": DAY, "presentation": "full_it"}
    )
    assert result == RESULT
    request.assert_awaited_once_with("mass", DAY)


@pytest.mark.asyncio
async def test_direct_mode_after_a_date_tool_skips_only_the_final_model_call(monkeypatch):
    class DateThenRead(ScriptedModel):
        async def ainvoke(self, messages):
            self.calls += 1
            if self.calls == 1:
                return AIMessage(content="", tool_calls=[
                    {"name": "calculate_date", "id": "date-1", "args": {"query": "next tuesday"}}
                ])
            if self.calls == 2:
                return AIMessage(content="", tool_calls=[reading_call()])
            raise AssertionError("Unexpected third model call")

    model = DateThenRead("full_it")
    monkeypatch.setattr(graph, "get_llm", lambda: model)
    date_tool = AsyncMock()
    date_tool.ainvoke.return_value = DAY
    lookup = AsyncMock()
    lookup.ainvoke.return_value = deepcopy(RESULT)
    monkeypatch.setattr(graph, "TOOLS_REGISTRY", {**graph.TOOLS_REGISTRY,
                        "calculate_date": date_tool, "get_liturgical_readings": lookup})
    reply = await run_chat([ChatMessage(role="user", content=f"Recupera le letture del {DAY}")])
    assert reply == format_readings(RESULT, "full_it")
    assert model.calls == 2
    date_tool.ainvoke.assert_awaited_once()
    lookup.ainvoke.assert_awaited_once()


def test_invalid_metadata_does_not_invent_a_title():
    payload = deepcopy(RESULT)
    payload["data"]["metadata"] = "invalid metadata"
    answer = format_readings(payload, "full_it")
    assert "Titolo della celebrazione non disponibile nei dati recuperati." in answer
    assert TITLE not in answer
