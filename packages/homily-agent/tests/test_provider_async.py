"""No paid requests: exercise installed provider adapters at the HTTP boundary."""

import asyncio
import socket

import httpx
import pytest
from langchain_core.language_models.chat_models import BaseChatModel

from prete_agent_support.llm import create_llm


@pytest.mark.asyncio
@pytest.mark.parametrize("key,package", [
    ("OPENAI_API_KEY", "langchain_openai"),
    ("ANTHROPIC_API_KEY", "langchain_anthropic"),
    ("GOOGLE_API_KEY", "langchain_google_genai"),
])
async def test_factory_native_async_adapter_cancelled_without_retry(monkeypatch, key, package):
    for name in ("TEST_MODE", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY",
                 "GEMINI_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(key, "fixture-not-a-real-key")
    monkeypatch.setenv("ANTHROPIC_MODEL_NAME", "claude-sonnet-4-6")
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "false")
    entered = asyncio.Event()
    cancelled = asyncio.Event()
    calls = []

    async def send(self, request, **kwargs):
        calls.append(request)
        entered.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    def forbid_network(*args, **kwargs):
        raise AssertionError("Unexpected unmocked network call")

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    if key == "ANTHROPIC_API_KEY":
        # Anthropic 1.17.0 uses httpx2, not httpx.
        import httpx2

        monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    monkeypatch.setattr(socket.socket, "connect", forbid_network)
    monkeypatch.setattr(socket.socket, "connect_ex", forbid_network)
    monkeypatch.setattr(socket, "getaddrinfo", forbid_network)

    model = create_llm(timeout=45, max_retries=0, max_tokens=4096)
    assert type(model).__module__.startswith(package)
    assert type(model)._agenerate is not BaseChatModel._agenerate
    assert model.max_retries == 0
    task = asyncio.create_task(model.ainvoke("fixture"))
    signal = asyncio.create_task(entered.wait())
    try:
        done, _ = await asyncio.wait({task, signal}, timeout=5, return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            task.result()  # Surface pre-transport failures instead of masking them as timeouts.
        assert signal in done, "Provider did not reach the intercepted async HTTP transport"
    finally:
        signal.cancel()
        task.cancel()
        outcomes = await asyncio.gather(task, return_exceptions=True)
        await asyncio.gather(signal, return_exceptions=True)
    assert isinstance(outcomes[0], asyncio.CancelledError)
    assert cancelled.is_set()
    assert len(calls) == 1
