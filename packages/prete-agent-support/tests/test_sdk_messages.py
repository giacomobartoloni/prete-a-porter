"""Actual SDK handler/JSON-RPC tests; no external provider or network service."""

import asyncio
from uuid import uuid4

import httpx
import pytest
from a2a.client import ClientConfig, create_client
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import add_a2a_routes_to_fastapi, create_agent_card_routes, create_jsonrpc_routes
from a2a.types import (
    AgentCapabilities, AgentCard, AgentInterface, AgentSkill, InvalidParamsError,
    ListTasksRequest, Message, Part, Role, StreamResponse, Task, TaskState, UnsupportedOperationError,
)
from fastapi import FastAPI

from prete_agent_support.retention import BoundedTaskStore
from prete_agent_support.sdk_messages import InvalidAgentResult, read_object, send_direct, structured_message


class EchoExecutor(AgentExecutor):
    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        request = read_object(context.message)
        operation = request.get("operation")
        if operation == "raise":
            raise InvalidParamsError("fixture failure")
        result = (
            {"status": "success", "echo": request}
            if operation == "echo"
            else {"status": "error", "code": "unknown_operation"}
        )
        await event_queue.enqueue_event(structured_message(
            result, role=Role.ROLE_AGENT, context_id=context.context_id or "",
        ))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise UnsupportedOperationError("No direct-message task to cancel")


@pytest.mark.asyncio
@pytest.mark.parametrize("max_bytes,expected_tasks", [(1000000, 3), (1, 0)])
async def test_direct_and_failure_retention_through_real_sdk_handler(max_bytes, expected_tasks):
    url = "http://agent.test"
    card = AgentCard(
        name="Retention test", description="Fixture", version="0.1.0",
        supported_interfaces=[AgentInterface(url=url + "/", protocol_binding="JSONRPC", protocol_version="1.0")],
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        default_input_modes=["application/json"], default_output_modes=["application/json"],
        skills=[AgentSkill(id="echo", name="Echo", description="Fixture", tags=["test"])],
    )
    handler = DefaultRequestHandler(
        agent_executor=EchoExecutor(),
        task_store=BoundedTaskStore(max_tasks=3, max_bytes=max_bytes),
        agent_card=card,
    )
    app = FastAPI()
    add_a2a_routes_to_fastapi(
        app, agent_card_routes=create_agent_card_routes(card),
        jsonrpc_routes=create_jsonrpc_routes(handler, rpc_url="/"),
    )
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=url) as http:
            client = await create_client(url, ClientConfig(
                httpx_client=http, streaming=False, polling=False,
                supported_protocol_bindings=["JSONRPC"],
            ))
            async with client:
                for _ in range(10):
                    assert await send_direct(client, {"operation": "echo", "count": 650}) == {
                        "status": "success", "echo": {"operation": "echo", "count": 650},
                    }
                assert await send_direct(client, {"operation": "unknown"}) == {
                    "status": "error", "code": "unknown_operation",
                }
                assert not (await client.list_tasks(ListTasksRequest())).tasks

                async def fail():
                    response = await http.post("/", headers={"A2A-Version": "1.0"}, json={
                        "jsonrpc": "2.0", "id": uuid4().hex, "method": "SendMessage",
                        "params": {"message": {"messageId": uuid4().hex, "role": "ROLE_USER",
                                               "parts": [{"data": {"operation": "raise"}}]}},
                    })
                    assert "error" in response.json(), response.text

                await asyncio.wait_for(asyncio.gather(*(fail() for _ in range(8))), timeout=15)
                tasks = (await client.list_tasks(ListTasksRequest())).tasks
                assert len(tasks) == expected_tasks
                assert all(t.status.state == TaskState.TASK_STATE_FAILED for t in tasks)
                assert (await send_direct(client, {"operation": "echo"}))["status"] == "success"
    finally:
        await handler.aclose()


class StubClient:
    def __init__(self, responses):
        self.responses = responses

    async def send_message(self, request):
        for response in self.responses:
            yield response


def reply(payload, role=Role.ROLE_AGENT):
    return StreamResponse(message=structured_message(payload, role=role))


@pytest.mark.asyncio
@pytest.mark.parametrize("responses", [
    [],
    [StreamResponse(task=Task(id="not-a-message"))],
    [reply({"status": "success"}, Role.ROLE_USER)],
    [reply({"status": "unexpected"})],
    [StreamResponse(message=Message(role=Role.ROLE_AGENT, parts=[Part(text="not structured")]))],
    [StreamResponse(message=Message(role=Role.ROLE_AGENT, parts=[Part(data=structured_message({"status": "success"}, role=Role.ROLE_AGENT).parts[0].data, media_type="text/plain")]))],
    [reply({"status": "success"}), reply({"status": "success"})],
])
async def test_invalid_remote_results_are_not_success(responses):
    with pytest.raises(InvalidAgentResult):
        await send_direct(StubClient(responses), {"operation": "echo"})


@pytest.mark.parametrize("media_type", ["application/json", "Application/JSON", "APPLICATION/JSON"])
def test_read_object_accepts_case_insensitive_json_media_type(media_type):
    message = structured_message({"status": "success"}, role=Role.ROLE_AGENT)
    message.parts[0].media_type = media_type

    assert read_object(message) == {"status": "success"}
