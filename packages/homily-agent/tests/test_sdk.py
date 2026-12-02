"""SDK deadline and cancellation against the real async Homily graph."""

import asyncio
import json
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
                                preferences={"target_word_count": 200, "tone": "conversational"})
            assert result["status"] == "success"
            assert result["data"]["homily"]["liturgical_date"] == READINGS["date"]
            assert observed[0]["existing_draft"] == "complete fixture draft"
            assert observed[0]["target_word_count"] == 200
            assert type(observed[0]["target_word_count"]) is int
            assert len(observed) == 1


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
