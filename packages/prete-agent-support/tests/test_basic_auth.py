"""Regression tests for the application auth policy on the actual SDK routes."""

import pytest
from a2a.server.agent_execution import AgentExecutor
from a2a.types import AgentSkill, Role
from fastapi.testclient import TestClient

from prete_agent_support.auth import resolve_basic_auth_credentials
from prete_agent_support.sdk_messages import structured_message
from prete_agent_support.sdk_server import create_sdk_app

DISPOSABLE_USER = "a2a-test"
DISPOSABLE_PASS = "a2a-test-secret"


class Executor(AgentExecutor):
    async def execute(self, context, event_queue):
        raise AssertionError("Auth tests must not invoke the executor")

    async def cancel(self, context, event_queue):
        raise AssertionError("Auth tests must not invoke the executor")


def app():
    return create_sdk_app(
        executor=Executor(), name="auth_test", description="Auth regression",
        agent_url="http://testserver",
        skills=[AgentSkill(id="test", name="Test", description="Test", tags=["test"])],
    )


@pytest.fixture(autouse=True)
def _clear_auth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("A2A_BASIC_AUTH_USERNAME", raising=False)
    monkeypatch.delenv("A2A_BASIC_AUTH_PASSWORD", raising=False)
    monkeypatch.delenv("A2A_ALLOW_UNAUTHENTICATED", raising=False)


def test_resolve_rejects_missing_pair() -> None:
    with pytest.raises(ValueError, match="complete"):
        resolve_basic_auth_credentials(None, None)


def test_resolve_rejects_username_only() -> None:
    with pytest.raises(ValueError, match="partial"):
        resolve_basic_auth_credentials(DISPOSABLE_USER, None)


def test_resolve_rejects_password_only() -> None:
    with pytest.raises(ValueError, match="partial"):
        resolve_basic_auth_credentials(None, DISPOSABLE_PASS)


def test_resolve_rejects_blank_as_incomplete() -> None:
    with pytest.raises(ValueError, match="partial|complete"):
        resolve_basic_auth_credentials("  ", DISPOSABLE_PASS)


def test_resolve_preserves_padded_credential_bytes() -> None:
    """Configured padding is significant; strip only to reject whitespace-only."""
    padded_user = " a2a-test "
    padded_pass = " padded-secret "
    user, password = resolve_basic_auth_credentials(padded_user, padded_pass)
    assert user == padded_user
    assert password == padded_pass


def test_resolve_accepts_complete_pair() -> None:
    user, password = resolve_basic_auth_credentials(DISPOSABLE_USER, DISPOSABLE_PASS)
    assert user == DISPOSABLE_USER
    assert password == DISPOSABLE_PASS


def test_resolve_explicit_unauthenticated_mode_allows_empty_pair() -> None:
    assert resolve_basic_auth_credentials(
        None, None, allow_unauthenticated=True
    ) == (None, None)


def test_resolve_explicit_unauthenticated_mode_still_rejects_partial() -> None:
    with pytest.raises(ValueError, match="partial"):
        resolve_basic_auth_credentials(
            DISPOSABLE_USER, None, allow_unauthenticated=True
        )


@pytest.mark.parametrize("username,password", [
    ("user", None), (None, "secret"), ("   ", "secret"), ("user", "   "),
])
def test_app_rejects_partial_pair(monkeypatch, username, password):
    if username is not None:
        monkeypatch.setenv("A2A_BASIC_AUTH_USERNAME", username)
    if password is not None:
        monkeypatch.setenv("A2A_BASIC_AUTH_PASSWORD", password)
    with pytest.raises(ValueError, match="partial"):
        app()


def test_app_requires_complete_credentials():
    with pytest.raises(ValueError, match="complete"):
        app()


def test_actual_sdk_routes_fail_closed_and_preserve_credentials(monkeypatch):
    username, password = " a2a-test ", " padded-secret "
    monkeypatch.setenv("A2A_BASIC_AUTH_USERNAME", username)
    monkeypatch.setenv("A2A_BASIC_AUTH_PASSWORD", password)
    with TestClient(app()) as client:
        assert client.get("/health").status_code == 200
        card = "/.well-known/agent-card.json"
        assert client.get(card).status_code == 401
        assert client.get(card, headers={"Authorization": "Basic not-base64"}).status_code == 401
        assert client.get(card, auth=("wrong", "creds")).status_code == 401
        assert client.get(card, auth=(username.strip(), password.strip())).status_code == 401
        response = client.get(card, auth=(username, password))
        assert response.status_code == 200
        assert response.json()["securitySchemes"]["basic"]["httpAuthSecurityScheme"]["scheme"] == "Basic"
        for method in ("SendMessage", "GetTask", "ListTasks", "CancelTask"):
            assert client.post("/", json={"jsonrpc": "2.0", "id": "test", "method": method}).status_code == 401


def test_authenticated_principal_is_available_to_sdk_call_context(monkeypatch):
    monkeypatch.setenv("A2A_BASIC_AUTH_USERNAME", DISPOSABLE_USER)
    monkeypatch.setenv("A2A_BASIC_AUTH_PASSWORD", DISPOSABLE_PASS)
    observed = []

    class ContextExecutor(AgentExecutor):
        async def execute(self, context, event_queue):
            user = context.call_context.user
            observed.append((user.is_authenticated, user.user_name))
            await event_queue.enqueue_event(structured_message(
                {"status": "success"}, role=Role.ROLE_AGENT,
                context_id=context.context_id or "",
            ))

        async def cancel(self, context, event_queue):
            raise AssertionError("This direct message cannot be cancelled")

    sdk_app = create_sdk_app(
        executor=ContextExecutor(), name="auth_test", description="Auth regression",
        agent_url="http://testserver",
        skills=[AgentSkill(id="test", name="Test", description="Test", tags=["test"])],
    )
    request = {
        "jsonrpc": "2.0", "id": "principal", "method": "SendMessage",
        "params": {"message": {"messageId": "principal", "role": "ROLE_USER",
                   "parts": [{"data": {"operation": "capture"}}]}},
    }

    with TestClient(sdk_app) as client:
        response = client.post("/", auth=(DISPOSABLE_USER, DISPOSABLE_PASS),
                               headers={"A2A-Version": "1.0"}, json=request)

    assert response.status_code == 200
    assert observed == [(True, DISPOSABLE_USER)]


def test_explicit_development_opt_in(monkeypatch):
    monkeypatch.setenv("A2A_ALLOW_UNAUTHENTICATED", "true")
    with TestClient(app()) as client:
        response = client.get("/.well-known/agent-card.json")
        assert response.status_code == 200
        assert not response.json().get("securitySchemes")
