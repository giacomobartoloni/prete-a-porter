"""Disposable A2A 1.0 SDK spike; no production imports or provider calls.

Run with Python 3.12 and a2a-sdk[fastapi]==1.3.1 plus uvicorn.
The mock agent supports one structured operation and a bounded slow operation.
"""
import asyncio
import base64
import hmac
import socket
from contextlib import asynccontextmanager
from importlib.metadata import version
from uuid import uuid4

import httpx
import uvicorn
from a2a.client import ClientConfig, create_client
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import (
    add_a2a_routes_to_fastapi,
    create_agent_card_routes,
    create_jsonrpc_routes,
)
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import (
    AgentCapabilities, AgentCard, AgentInterface, AgentSkill,
    HTTPAuthSecurityScheme, InvalidParamsError, ListTasksRequest, Message,
    Part, Role, SecurityRequirement, SecurityScheme, SendMessageRequest,
    StringList, TaskState, UnsupportedOperationError,
)
from fastapi import FastAPI, Request, Response
from google.protobuf.json_format import MessageToDict, ParseDict
from google.protobuf.struct_pb2 import Value

# Deliberately fake local fixture credentials; never use deployment secrets.
AUTH = ("spike", "local-fixture")
AUTH_HEADER = "Basic " + base64.b64encode(":".join(AUTH).encode()).decode()


def data_part(payload: dict) -> Part:
    return Part(data=ParseDict(payload, Value()), media_type="application/json")


def read_data(message: Message) -> dict:
    if len(message.parts) != 1 or not message.parts[0].HasField("data"):
        raise InvalidParamsError("Expected one structured data part")
    payload = MessageToDict(message.parts[0].data)
    if not isinstance(payload, dict):
        raise InvalidParamsError("Expected an object")
    return payload


class ProbeExecutor(AgentExecutor):
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.stopped = asyncio.Event()
        self.calls = 0
        self.slow_calls = 0
        self.deadlines = 0
        self.completed_slow = 0

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        if context.message is None:
            raise InvalidParamsError("Missing message")
        request = read_data(context.message)
        operation = request.get("operation")
        if operation == "raise":
            # Simulate an uncaught executor error independently of ordinary
            # domain rejection. The SDK may synthesize a failed Task.
            raise InvalidParamsError("Injected executor failure")
        if operation not in {"echo", "slow"}:
            await event_queue.enqueue_event(Message(
                message_id=uuid4().hex,
                role=Role.ROLE_AGENT,
                context_id=context.context_id or "",
                parts=[data_part({"status": "error", "code": "unknown_operation"})],
            ))
            return
        self.calls += 1
        if operation == "slow":
            self.slow_calls += 1
            self.started.set()
            try:
                # A server-owned deadline bounds detached work even if a
                # disconnected client does not cancel the SDK producer.
                async with asyncio.timeout(0.7):
                    await asyncio.sleep(10)
                self.completed_slow += 1
            except TimeoutError:
                self.deadlines += 1
                result = {"status": "error", "code": "deadline_exceeded"}
            finally:
                self.stopped.set()
        else:
            result = {"status": "success", "echo": request}
        await event_queue.enqueue_event(Message(
            message_id=uuid4().hex,
            role=Role.ROLE_AGENT,
            context_id=context.context_id or "",
            parts=[data_part(result)],
        ))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        # Message-only interactions have no externally addressable task.
        raise UnsupportedOperationError("No task to cancel")


def build_app(url: str, executor: ProbeExecutor) -> FastAPI:
    card = AgentCard(
        name="A2A SDK spike", description="Structured-message mock", version="0.1.0",
        supported_interfaces=[AgentInterface(
            url=url + "/", protocol_binding="JSONRPC", protocol_version="1.0",
        )],
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        default_input_modes=["application/json"],
        default_output_modes=["application/json"],
        skills=[AgentSkill(id="echo", name="Echo", description="Echo data", tags=["test"])],
        security_schemes={"basic": SecurityScheme(
            http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="Basic"),
        )},
        security_requirements=[SecurityRequirement(schemes={"basic": StringList()})],
    )
    handler = DefaultRequestHandler(
        agent_executor=executor, task_store=InMemoryTaskStore(), agent_card=card,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            yield
        finally:
            await handler.aclose()

    app = FastAPI(lifespan=lifespan)

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        if request.url.path != "/health" and not hmac.compare_digest(
            request.headers.get("authorization", ""), AUTH_HEADER
        ):
            return Response(status_code=401, headers={"WWW-Authenticate": "Basic"})
        return await call_next(request)

    @app.get("/health")
    async def health():
        return {"status": "healthy"}

    add_a2a_routes_to_fastapi(
        app,
        agent_card_routes=create_agent_card_routes(card),
        jsonrpc_routes=create_jsonrpc_routes(handler, rpc_url="/"),
    )
    return app


async def send(client, payload: dict) -> dict:
    request = SendMessageRequest(message=Message(
        message_id=uuid4().hex, role=Role.ROLE_USER, parts=[data_part(payload)],
    ))
    responses = [response async for response in client.send_message(request)]
    assert len(responses) == 1, responses
    response = responses[0]
    assert response.HasField("message"), response
    assert response.message.role == Role.ROLE_AGENT
    assert not response.message.task_id
    return read_data(response.message)


async def probe(url: str, executor: ProbeExecutor) -> None:
    async with httpx.AsyncClient(base_url=url, timeout=5) as raw:
        assert (await raw.get("/health")).status_code == 200
        assert (await raw.get("/.well-known/agent-card.json")).status_code == 401
        assert (await raw.post("/", json={})).status_code == 401
        assert (await raw.get("/.well-known/agent-card.json", auth=("spike", "wrong"))).status_code == 401
        print("PASS unauthenticated health and rejected missing/wrong auth", flush=True)

    async with httpx.AsyncClient(auth=AUTH, timeout=5, follow_redirects=False) as http:
        card_response = await http.get(url + "/.well-known/agent-card.json")
        card_response.raise_for_status()
        card_json = card_response.json()
        assert card_json["supportedInterfaces"][0]["protocolVersion"] == "1.0"
        assert card_json["securitySchemes"]["basic"]["httpAuthSecurityScheme"]["scheme"] == "Basic"
        client = await create_client(url, ClientConfig(
            httpx_client=http, streaming=False, polling=False,
            supported_protocol_bindings=["JSONRPC"],
        ))
        async with client:
            payload = {"operation": "echo", "date": "2026-12-06", "word_count": 650}
            for _ in range(25):
                reply = await send(client, payload)
                assert reply == {"status": "success", "echo": payload}
            assert executor.calls == 25
            print("PASS 25 native structured direct-message round trips", flush=True)
            tasks = await client.list_tasks(ListTasksRequest())
            assert not tasks.tasks, tasks
            print("PASS no listed tasks after 25 direct responses", flush=True)

            # A domain rejection is a typed direct result, not a wire error.
            rejected = await send(client, {"operation": "unknown"})
            assert rejected == {"status": "error", "code": "unknown_operation"}
            assert executor.calls == 25
            assert not (await client.list_tasks(ListTasksRequest())).tasks
            print("PASS domain rejection does not persist a task", flush=True)

            # A malformed protocol request should fail before executor dispatch.
            invalid = await http.post(url + "/", headers={"A2A-Version": "1.0"}, json={
                "jsonrpc": "2.0", "id": "missing-message", "method": "SendMessage",
                "params": {},
            })
            assert "error" in invalid.json(), invalid.text
            assert executor.calls == 25
            assert not (await client.list_tasks(ListTasksRequest())).tasks
            print("PASS malformed wire request rejected without a task", flush=True)

            # Explicitly inject an exception in the executor. The v1.3.1
            # handler can synthesize and persist a failed task even in direct mode.
            for i in range(2):
                failure = await http.post(url + "/", headers={"A2A-Version": "1.0"}, json={
                    "jsonrpc": "2.0", "id": f"failure-{i}", "method": "SendMessage",
                    "params": {"message": {"messageId": uuid4().hex, "role": "ROLE_USER",
                                           "parts": [{"data": {"operation": "raise"}}]}},
                })
                assert "error" in failure.json(), failure.text
            assert executor.calls == 25
            failed_tasks = (await client.list_tasks(ListTasksRequest())).tasks
            assert len(failed_tasks) == 2, failed_tasks
            assert all(t.status.state == TaskState.TASK_STATE_FAILED for t in failed_tasks)
            baseline = {t.id for t in failed_tasks}
            print("OBSERVATION two executor exceptions persisted two FAILED tasks", flush=True)

            # Connected client receives a typed timeout result; no task created.
            assert await send(client, {"operation": "slow"}) == {
                "status": "error", "code": "deadline_exceeded",
            }
            assert executor.deadlines == 1
            assert {t.id for t in (await client.list_tasks(ListTasksRequest())).tasks} == baseline
            print("PASS connected deadline produces typed domain error, no new task", flush=True)
            executor.started.clear()
            executor.stopped.clear()

            # Exercise the actual TCP transport, not ASGITransport. Cancel caller
            # after the executor starts and observe whether work survives.
            caller = asyncio.create_task(send(client, {"operation": "slow"}))
            await asyncio.wait_for(executor.started.wait(), timeout=3)
            caller.cancel()
            try:
                await caller
            except asyncio.CancelledError:
                pass
            else:
                raise AssertionError("Expected cancellation at client")
            await asyncio.wait_for(executor.stopped.wait(), timeout=3)
            assert executor.slow_calls == 2 and executor.completed_slow == 0
            print(f"OBSERVATION caller cancellation: additional_server_deadlines={executor.deadlines - 1}; "
                  "0 means upstream stopped before its own deadline; "
                  "1 means server deadline was needed", flush=True)
            assert {t.id for t in (await client.list_tasks(ListTasksRequest())).tasks} == baseline
            print("PASS bounded server work and no additional task after caller cancellation", flush=True)


async def main() -> None:
    print("SDK", version("a2a-sdk"), flush=True)
    assert version("a2a-sdk") == "1.3.1"
    executor = ProbeExecutor()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(
            build_app(url, executor), log_level="warning", lifespan="on",
            timeout_graceful_shutdown=2,
        ))
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if serving.done():
                        await serving
                        raise RuntimeError("Server exited before startup")
                    await asyncio.sleep(0.01)
            await probe(url, executor)
        finally:
            server.should_exit = True
            await asyncio.wait_for(serving, timeout=6)
    print("PASS graceful shutdown", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
