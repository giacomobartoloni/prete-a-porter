"""HTTP boundaries with persisted-account and quota test doubles."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import chainlit as cl
import pytest
from chainlit.auth.jwt import create_jwt
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from prete_chat import api_key_routes as routes
from prete_chat.api_keys import issue_token

ORIGIN = "http://localhost:3000"
SECRET = "fixture-service-secret"
OWNER = uuid4()


@pytest.fixture
def store():
    return SimpleNamespace(
        account=AsyncMock(return_value=OWNER),
        list_keys=AsyncMock(return_value=[]),
        create=AsyncMock(return_value="pap_mcp_" + "A" * 43),
        revoke=AsyncMock(return_value=True),
        authenticate=AsyncMock(return_value="person@example.test"),
    )


@pytest.fixture
async def client(monkeypatch, store):
    monkeypatch.setenv("CHAINLIT_AUTH_SECRET", "fixture-cookie-signing-secret-not-for-production")
    app = FastAPI()
    app.include_router(routes.create_router(store, origin=ORIGIN, service_key=SECRET))
    async with AsyncClient(transport=ASGITransport(app=app), base_url=ORIGIN) as http:
        yield http


def login(client):
    client.cookies.set("access_token", create_jwt(cl.User(identifier="person@example.test")))


def test_token_entropy_and_digest():
    import hashlib
    token, digest, prefix = issue_token()
    assert len(token) == 51 and token.startswith("pap_mcp_")
    assert hashlib.sha256(token.encode()).hexdigest() == digest
    assert token.startswith(prefix) and token != prefix
    assert issue_token()[0] != token


@pytest.mark.asyncio
async def test_cookie_and_existing_account(client, store):
    assert (await client.get(routes.PAGE)).status_code == 401
    login(client)
    assert (await client.get(routes.PAGE)).status_code == 200
    store.account.assert_awaited_with("person@example.test")
    assert (await client.get(routes.PAGE, headers={"Host": "evil.example"})).status_code == 403
    store.account.return_value = None
    assert (await client.get(routes.PAGE)).status_code == 401
    assert (await client.post(routes.PAGE, headers={"Origin": ORIGIN},
                              data={"name": "x", "days": 90})).status_code == 401
    store.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_creation_one_time_and_csrf(client, store):
    login(client)
    data = {"name": "Inspector", "days": 90}
    assert (await client.post(routes.PAGE, data=data)).status_code == 403
    assert (await client.post(routes.PAGE, headers={"Origin": "https://evil.example"}, data=data)).status_code == 403
    store.create.assert_not_awaited()
    created = await client.post(routes.PAGE, headers={"Origin": ORIGIN}, data=data)
    assert created.status_code == 200
    assert store.create.return_value in created.text
    assert created.headers["cache-control"] == "no-store"
    store.create.assert_awaited_once_with(OWNER, "Inspector", 90)
    listed = await client.get(routes.PAGE)
    assert store.create.return_value not in listed.text
    assert (await client.post(routes.PAGE, headers={"Origin": ORIGIN},
                              data={"name": "x", "days": 999})).status_code == 400


@pytest.mark.asyncio
async def test_revocation_owner_from_cookie(client, store):
    login(client)
    key = uuid4()
    path = f"{routes.PAGE}/{key}/revoke"
    assert (await client.post(path)).status_code == 403
    assert (await client.post(path, headers={"Origin": ORIGIN})).status_code == 303
    store.revoke.assert_awaited_once_with(OWNER, key)
    store.revoke.return_value = False
    assert (await client.post(path, headers={"Origin": ORIGIN})).status_code == 404


@pytest.mark.asyncio
async def test_internal_authority_and_shared_quota(client, store, monkeypatch):
    quota = AsyncMock(return_value=SimpleNamespace(ok=True))
    monkeypatch.setattr(routes.runner, "check_quota", quota)
    path = "/internal/mcp/authorize"
    data = {"digest": "a" * 64, "consume": False}
    assert (await client.post(path, json=data)).status_code == 403
    headers = {"Authorization": f"Bearer {SECRET}"}
    assert (await client.post(path, headers=headers, json=data)).status_code == 200
    quota.assert_not_awaited()
    store.authenticate.assert_awaited_with(data["digest"], record_use=False)
    for digest in ("a" * 64, "b" * 64):
        assert (await client.post(path, headers=headers, json={"digest": digest, "consume": True})).status_code == 200
    assert quota.await_count == 2
    quota.assert_awaited_with("person@example.test")
    quota.return_value = SimpleNamespace(ok=False)
    assert (await client.post(path, headers=headers, json={**data, "consume": True})).status_code == 429
    store.authenticate.return_value = None
    assert (await client.post(path, headers=headers, json={**data, "consume": True})).status_code == 401
    assert quota.await_count == 3
    assert (await client.post(path, headers=headers, json={**data, "user_id": "victim"})).status_code == 400
