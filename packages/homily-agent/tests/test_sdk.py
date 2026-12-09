"""SDK deadline and cancellation against the real async Homily graph."""

import asyncio
import json
import logging
import threading
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from langchain_core.messages import AIMessage

from homily_agent.generator import HomilyGenerator
from homily_agent.graph import create_homily_graph
from homily_agent.main import HomilyAgentHandler
from homily_agent.sdk import create_homily_app

URL = "http://homily.test"
AUTH = ("fixture", "fixture-password")
HEADERS = {"A2A-Version": "1.0"}
READINGS = {
    "date": "2026-05-19", "occasion": "mass",
    **{key: {"reference": "fixture reference", "text": "fixture text", "type": kind}
       for key, kind in [("first_reading", "First"), ("psalm", "Psalm"), ("gospel", "Gospel")]},
}


@pytest.fixture
def credentials(monkeypatch):
    monkeypatch.setenv("A2A_BASIC_AUTH_USERNAME", AUTH[0])
    monkeypatch.setenv("A2A_BASIC_AUTH_PASSWORD", AUTH[1])
    monkeypatch.delenv("A2A_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.delenv("HOMILY_REQUEST_TIMEOUT_SECONDS", raising=False)


def rpc(operation="generate", **params):
    return {"jsonrpc": "2.0", "id": uuid4().hex, "method": "SendMessage",
            "params": {"message": {"messageId": uuid4().hex, "role": "ROLE_USER",
                                   "parts": [{"data": {"operation": operation,
                                                      "liturgical_data": READINGS, **params}}]}}}


def handler_with(model, corpus=None):
    handler = HomilyAgentHandler()
    handler.graph = create_homily_graph(generator=HomilyGenerator(corpus, llm=model))
    return handler


async def call(http, **params):
    response = await http.post("/", headers=HEADERS, json=rpc(**params))
    assert response.status_code == 200
    return response.json()["result"]["message"]["parts"][0]["data"]


@pytest.mark.asyncio
async def test_invalid_request_logs_safe_field_diagnostics(credentials, caplog):
    handler = AsyncMock()
    app = create_homily_app(handler, agent_url=URL)
    sensitive_value = "private-target-word-count-value"

    with caplog.at_level(logging.WARNING, logger="homily_agent.sdk"):
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH
            ) as http:
                result = await call(
                    http,
                    preferences={"target_word_count": sensitive_value},
                )

    assert result == {"status": "error", "error": "invalid_request"}
    assert "target_word_count" in caplog.text
    assert "int_type" in caplog.text
    assert sensitive_value not in caplog.text
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_request_redacts_unknown_field_names(credentials, caplog):
    handler = AsyncMock()
    app = create_homily_app(handler, agent_url=URL)
    unknown_field = "private-user-supplied-field-name"

    with caplog.at_level(logging.WARNING, logger="homily_agent.sdk"):
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH
            ) as http:
                result = await call(http, **{unknown_field: "ignored-value"})

    assert result == {"status": "error", "error": "invalid_request"}
    assert "<unknown>" in caplog.text
    assert "extra_forbidden" in caplog.text
    assert unknown_field not in caplog.text
    assert "ignored-value" not in caplog.text
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_request_logs_safe_domain_reason(credentials, caplog):
    handler = AsyncMock()
    app = create_homily_app(handler, agent_url=URL)
    sensitive_value = "private-date-value"
    liturgical_data = {
        **READINGS,
        "metadata": {
            "date": sensitive_value,
            "occasion": "mass",
            "season": "Ordinary",
            "color": "Green",
            "year_cycle": "A",
            "sunday_or_weekday": "Weekday",
        },
    }

    with caplog.at_level(logging.WARNING, logger="homily_agent.sdk"):
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH
            ) as http:
                result = await call(http, liturgical_data=liturgical_data)

    assert result == {"status": "error", "error": "invalid_request"}
    assert "metadata_date_conflict" in caplog.text
    assert sensitive_value not in caplog.text
    handler.assert_not_awaited()


async def list_tasks(http):
    response = await http.post("/", headers=HEADERS, json={
        "jsonrpc": "2.0", "id": "list", "method": "ListTasks", "params": {},
    })
    return response.json()["result"].get("tasks", [])


@pytest.mark.asyncio
async def test_unsupported_media_type_uses_standard_rpc_error(credentials):
    handler = AsyncMock()
    app = create_homily_app(handler, agent_url=URL)
    request = {
        "jsonrpc": "2.0", "id": "unsupported-media", "method": "SendMessage",
        "params": {"message": {"messageId": "unsupported-media", "role": "ROLE_USER",
                   "parts": [{"raw": "dGNr", "mediaType": "application/x-unsupported-test"}]}},
    }
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://homily.test", auth=AUTH) as http:
            response = await http.post("/", headers=HEADERS, json=request)

    assert response.status_code == 200
    assert response.json()["error"]["code"] == -32005
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_graph_provider_cancelled_at_deadline(credentials):
    entered = asyncio.Event()
    cancelled = asyncio.Event()
    calls = []

    class SlowModel:
        async def ainvoke(self, messages):
            calls.append(messages)
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

    app = create_homily_app(handler_with(SlowModel()), agent_url=URL, timeout=0.15)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH) as http:
            pending = asyncio.create_task(call(http))
            await asyncio.wait_for(entered.wait(), 2)
            result = await asyncio.wait_for(pending, 2)
            assert result == {"status": "error", "error": "deadline_exceeded"}
            await asyncio.wait_for(cancelled.wait(), 2)
            assert len(calls) == 1
            assert not await list_tasks(http)


@pytest.mark.asyncio
async def test_retrieval_deadline_does_not_start_provider_or_release_capacity_early(credentials):
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    class SlowCorpus:
        def retrieve(self, query):
            entered.set()
            try:
                release.wait(timeout=5)
                return []
            finally:
                finished.set()

    model = AsyncMock()
    app = create_homily_app(handler_with(model, SlowCorpus()), agent_url=URL,
                            timeout=0.15, max_concurrent=1)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH) as http:
            try:
                pending = asyncio.create_task(call(http))
                assert await asyncio.to_thread(entered.wait, 2)
                assert await asyncio.wait_for(pending, 2) == {
                    "status": "error", "error": "deadline_exceeded",
                }
                assert not finished.is_set()
                assert await call(http) == {"status": "error", "error": "agent_busy"}
                model.ainvoke.assert_not_awaited()
            finally:
                release.set()
            assert await asyncio.to_thread(finished.wait, 2)
        # Lifespan shutdown drains the cancelled operation.
    model.ainvoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_expected_domain_rejection_and_unexpected_failure(credentials, caplog):
    handler = AsyncMock(side_effect=RuntimeError("private-provider-detail"))
    app = create_homily_app(handler, agent_url=URL)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH) as http:
            result = await call(http, operation="refine")
            assert result == {"status": "error", "error": "invalid_request"}
            handler.assert_not_awaited()
            response = await http.post("/", headers=HEADERS, json=rpc())
            assert response.json()["error"]["code"] == -32603
            assert "private-provider-detail" not in response.text
            assert "private-provider-detail" not in caplog.text
            tasks = await list_tasks(http)
            assert len(tasks) == 1
            assert tasks[0]["status"]["state"] == "TASK_STATE_FAILED"


@pytest.mark.asyncio
async def test_integral_word_count_and_full_draft_reach_real_model(credentials):
    observed = []

    class Model:
        async def ainvoke(self, messages):
            payload = json.loads(messages[-1].content)
            observed.append(payload)
            section = {"title": "fixture", "content": " ".join(["fixture"] * 50)}
            return AIMessage(content=json.dumps({key: section for key in
                ("introduction", "reading_reflection", "practical_application", "conclusion")}))

    app = create_homily_app(handler_with(Model()), agent_url=URL)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH) as http:
            result = await call(http, operation="refine", existing_draft="complete fixture draft",
                                preferences={"target_word_count": 200, "max_word_count": 200, "tone": "conversational"})
            assert result["status"] == "success"
            assert result["data"]["homily"]["liturgical_date"] == READINGS["date"]
            assert observed[0]["existing_draft"] == "complete fixture draft"
            assert observed[0]["target_word_count"] == 200
            assert type(observed[0]["target_word_count"]) is int
            assert type(observed[0]["preferences"]["max_word_count"]) is int
            assert observed[0]["word_count_range"]["maximum"] == 200
            assert "length_warning" not in result["data"]
            assert len(observed) == 1


@pytest.mark.asyncio
async def test_provider_output_limit_crosses_real_graph_as_structured_error(credentials, caplog):
    from openai import LengthFinishReasonError
    from openai.types.chat import ChatCompletion

    private_output = "private partial homily prose"
    completion = ChatCompletion(
        id="truncated",
        choices=[
            {
                "index": 0,
                "finish_reason": "length",
                "message": {"role": "assistant", "content": private_output},
            }
        ],
        created=0,
        model="fixture-model",
        object="chat.completion",
        usage={"completion_tokens": 8192, "prompt_tokens": 20, "total_tokens": 8212},
    )
    calls = []

    class TruncatedModel:
        async def ainvoke(self, messages):
            calls.append(messages)
            raise LengthFinishReasonError(completion=completion)

    app = create_homily_app(handler_with(TruncatedModel()), agent_url=URL)
    with caplog.at_level(logging.WARNING):
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH
            ) as http:
                response = await http.post(
                    "/", headers=HEADERS, json=rpc(preferences={"target_word_count": 1800})
                )

    assert response.status_code == 200
    result = response.json()["result"]["message"]["parts"][0]["data"]
    assert result == {
        "status": "error",
        "error": "output_token_limit",
        "message": "The model response reached its output limit before it could return a complete homily.",
    }
    assert len(calls) == 1
    assert private_output not in response.text
    assert private_output not in caplog.text
    assert "8192" in caplog.text


@pytest.mark.asyncio
async def test_chat_model_length_metadata_crosses_sdk_as_output_limit(credentials, caplog):
    private_output = "private partial homily prose"
    calls = []

    class TruncatedModel:
        async def ainvoke(self, messages):
            calls.append(messages)
            return AIMessage(
                content=private_output,
                response_metadata={"finish_reason": "length"},
            )

    app = create_homily_app(handler_with(TruncatedModel()), agent_url=URL)
    with caplog.at_level(logging.WARNING):
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH
            ) as http:
                response = await http.post(
                    "/", headers=HEADERS, json=rpc(preferences={"target_word_count": 1800})
                )

    assert response.status_code == 200
    result = response.json()["result"]["message"]["parts"][0]["data"]
    assert result == {
        "status": "error",
        "error": "output_token_limit",
        "message": "The model response reached its output limit before it could return a complete homily.",
    }
    assert len(calls) == 1
    assert private_output not in response.text
    assert private_output not in caplog.text


@pytest.mark.asyncio
async def test_anthropic_stop_reason_crosses_sdk_as_output_limit(credentials, caplog):
    private_output = "private partial homily prose"
    calls = []

    class TruncatedModel:
        async def ainvoke(self, messages):
            calls.append(messages)
            return AIMessage(
                content=private_output,
                response_metadata={"stop_reason": "max_tokens"},
            )

    app = create_homily_app(handler_with(TruncatedModel()), agent_url=URL)
    with caplog.at_level(logging.WARNING):
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH
            ) as http:
                response = await http.post(
                    "/", headers=HEADERS, json=rpc(preferences={"target_word_count": 1800})
                )

    assert response.status_code == 200
    result = response.json()["result"]["message"]["parts"][0]["data"]
    assert result["error"] == "output_token_limit"
    assert len(calls) == 1
    assert private_output not in response.text
    assert private_output not in caplog.text


@pytest.mark.asyncio
async def test_tcp_client_disconnect_is_bounded_by_server_deadline(credentials):
    import socket

    import uvicorn

    entered = asyncio.Event()
    cancelled = asyncio.Event()
    calls = []

    class SlowModel:
        async def ainvoke(self, messages):
            calls.append(messages)
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        app = create_homily_app(handler_with(SlowModel()), agent_url=url, timeout=0.3)
        server = uvicorn.Server(uvicorn.Config(app, lifespan="on", log_level="warning"))
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(3):
                while not server.started:
                    await asyncio.sleep(0.01)
            async with httpx.AsyncClient(base_url=url, auth=AUTH, trust_env=False) as http:
                pending = asyncio.create_task(call(http))
                await asyncio.wait_for(entered.wait(), 2)
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
            await asyncio.wait_for(cancelled.wait(), 2)
            assert len(calls) == 1
            async with httpx.AsyncClient(base_url=url, auth=AUTH, trust_env=False) as http:
                assert not await list_tasks(http)
        finally:
            server.should_exit = True
            await asyncio.wait_for(serving, 5)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["generate", "refine", "adjust_tone"])
async def test_real_graph_accepts_complete_short_output_with_length_warning(credentials, caplog, operation):
    private_key = "private-model-field"
    private_value = "private-model-content"
    names = ("introduction", "reading_reflection", "practical_application", "conclusion")
    draft = {
        key: {"title": key, "content": " ".join(["fixture"] * (352 if i < 2 else 351))}
        for i, key in enumerate(names)
    }
    model = AsyncMock()
    model.ainvoke.side_effect = [
        AIMessage(content=json.dumps({**draft, private_key: private_value})),
        AIMessage(content=json.dumps(draft)),
    ]
    app = create_homily_app(handler_with(model), agent_url=URL)
    params = {"operation": operation, "preferences": {"target_word_count": 1800}}
    if operation != "generate":
        params["existing_draft"] = "previous draft"
    with caplog.at_level(logging.WARNING):
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH) as http:
                result = await call(http, **params)
    assert result["status"] == "success"
    assert result["data"]["length_warning"] == {"target_word_count": 1800, "actual_word_count": 1406}
    assert sum(len(result["data"]["homily"][key]["content"].split()) for key in names) == 1406
    assert model.ainvoke.await_count == 2
    assert "extra_forbidden" in caplog.text
    assert private_key not in caplog.text
    assert private_value not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["generate", "refine", "adjust_tone"])
@pytest.mark.parametrize("malformed", [True, False])
async def test_real_graph_returns_domain_error_for_persistent_invalid_output(credentials, operation, malformed):
    section = {"title": "fixture", "content": " ".join(["fixture"] * 55)}
    draft = {key: section for key in ("introduction", "reading_reflection", "practical_application", "conclusion")}
    model = AsyncMock()
    model.ainvoke.return_value = AIMessage(content="not json" if malformed else json.dumps(draft))
    app = create_homily_app(handler_with(model), agent_url=URL)
    params = {"operation": operation, "preferences": {"target_word_count": 200, "max_word_count": 200}}
    if operation != "generate":
        params["existing_draft"] = "previous draft"
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH) as http:
            result = await call(http, **params)
    assert result == {"status": "error", "error": "invalid_model_output"}
    assert model.ainvoke.await_count == 2

@pytest.mark.asyncio
async def test_sdk_accepts_logical_reference_and_restores_integral_coordinate(credentials):
    handler = AsyncMock(return_value={"status": "success"})
    app = create_homily_app(handler, agent_url=URL)
    reference = {"source": "CCC", "locator": {"paragraph": 2629}}
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH
        ) as http:
            result = await call(http, references=[reference])
    assert result == {"status": "success"}
    received = handler.await_args.args[1]["references"]
    assert received == [reference]
    assert type(received[0]["locator"]["paragraph"]) is int


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reference",
    [
        {"source": "manual", "locator": {"document": "guide", "page": 1}},
        {"source": "CCC", "locator": {"paragraph": "2629"}},
        {"source": "CCC", "locator": {"paragraph": True}},
        {"source": "CCC", "locator": {"private-coordinate-name": {"value": 2629}}},
    ],
)
async def test_sdk_rejects_invalid_locator_before_execution(credentials, caplog, reference):
    handler = AsyncMock()
    app = create_homily_app(handler, agent_url=URL)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=URL, auth=AUTH
        ) as http:
            result = await call(http, references=[reference])
    assert result == {"status": "error", "error": "invalid_request"}
    handler.assert_not_awaited()
    assert "private-coordinate-name" not in caplog.text
