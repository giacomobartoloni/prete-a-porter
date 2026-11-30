"""Verify the official client over real TLS with disposable local certificates."""

import asyncio
import shutil
import socket
import subprocess

import pytest
import uvicorn
from a2a.server.agent_execution import AgentExecutor
from a2a.types import AgentSkill, Role

from chat_orchestrator.remote_agents import request_agent
from prete_agent_support.sdk_messages import structured_message
from prete_agent_support.sdk_server import create_sdk_app
from prete_agent_support.tls import client_tls_context, server_tls_options


@pytest.fixture
def tls_files(tmp_path):
    if not shutil.which("openssl"):
        pytest.skip("OpenSSL CLI required for disposable TLS fixtures")
    ca = tmp_path / "ca.crt"
    ca_key = tmp_path / "ca.key"
    cert = tmp_path / "server.crt"
    key = tmp_path / "server.key"
    csr = tmp_path / "server.csr"
    ext = tmp_path / "server.ext"
    ext.write_text("subjectAltName=DNS:localhost\nextendedKeyUsage=serverAuth\n")
    def run(*args):
        subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True)
    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=Fixture CA", "-keyout", ca_key, "-out", ca,
        "-addext", "basicConstraints=critical,CA:TRUE")
    run("req", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=localhost",
        "-keyout", key, "-out", csr)
    run("x509", "-req", "-in", csr, "-CA", ca, "-CAkey", ca_key,
        "-CAcreateserial", "-out", cert, "-days", "1", "-extfile", ext)
    return ca, cert, key


@pytest.mark.asyncio
async def test_sdk_https_trust_and_hostname_validation(monkeypatch, tls_files):
    ca, cert, key = tls_files
    monkeypatch.setenv("A2A_BASIC_AUTH_USERNAME", "fixture")
    monkeypatch.setenv("A2A_BASIC_AUTH_PASSWORD", "fixture-password")
    monkeypatch.setenv("A2A_TLS_CA_FILE", str(ca))
    monkeypatch.setenv("A2A_TLS_CERT_FILE", str(cert))
    monkeypatch.setenv("A2A_TLS_KEY_FILE", str(key))
    calls = []

    class Executor(AgentExecutor):
        async def execute(self, context, event_queue):
            calls.append(context.message)
            await event_queue.enqueue_event(structured_message(
                {"status": "success", "data": {"fixture": True}},
                role=Role.ROLE_AGENT, context_id=context.context_id or "",
            ))

        async def cancel(self, context, event_queue):
            raise AssertionError("Unexpected cancel")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        url = f"https://localhost:{port}"
        app = create_sdk_app(executor=Executor(), name="fixture", description="TLS test",
                             agent_url=url, skills=[AgentSkill(id="fixture", name="Fixture",
                             description="Fixture", tags=["test"])])
        server = uvicorn.Server(uvicorn.Config(
            app, lifespan="on", log_level="warning", **server_tls_options(url),
        ))
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.01)
            result = await request_agent(url, {"operation": "fixture"}, timeout=5)
            assert result == {"status": "success", "data": {"fixture": True}}
            assert len(calls) == 1
            with pytest.raises(Exception, match="certificate|SSL|connect|Connect"):
                await request_agent(f"https://127.0.0.1:{port}", {"operation": "fixture"}, timeout=5)
            monkeypatch.delenv("A2A_TLS_CA_FILE")
            with pytest.raises(Exception, match="certificate|SSL|connect|Connect"):
                await request_agent(url, {"operation": "fixture"}, timeout=5)
            assert len(calls) == 1
        finally:
            server.should_exit = True
            await asyncio.wait_for(serving, 5)


def test_tls_configuration_fails_closed(monkeypatch):
    for key in ("A2A_TLS_CERT_FILE", "A2A_TLS_KEY_FILE", "A2A_TLS_CA_FILE"):
        monkeypatch.delenv(key, raising=False)
    assert server_tls_options("http://localhost:8001") == {}
    with pytest.raises(ValueError, match="certificate and key"):
        server_tls_options("https://localhost:8001")
    monkeypatch.setenv("A2A_TLS_CERT_FILE", "/fixture.crt")
    with pytest.raises(ValueError, match="scheme"):
        server_tls_options("http://localhost:8001")
    with pytest.raises(ValueError, match="certificate and key"):
        server_tls_options("https://localhost:8001")
    monkeypatch.setenv("A2A_TLS_CA_FILE", "/ca.crt")
    with pytest.raises(ValueError, match="HTTPS"):
        client_tls_context("http://localhost:8001")
