"""Live opt-in Chainlit mount and private authority against PostgreSQL."""

import hashlib
import os
import re
from uuid import uuid4

import chainlit as cl
import httpx
import pytest

from prete_chat import auth, data_layer

pytestmark = pytest.mark.skipif(os.getenv("MCP_HTTP_TEST") != "true", reason="requires opt-in HTTP fixture")


@pytest.mark.asyncio
async def test_mounted_chainlit_and_personal_credentials():
    base = os.environ["PRETE_CHAT_URL"]
    secret = os.environ["MCP_INTERNAL_KEY"]
    email, password = f"mcp-{uuid4().hex}@example.test", "fixture-password"
    layer = data_layer.build()
    assert layer
    await layer.create_user(cl.User(identifier=email, metadata={
        auth.PASSWORD_METADATA_KEY: auth.hash_password(password),
    }))
    try:
        async with httpx.AsyncClient(base_url=base, timeout=10) as client:
            assert (await client.get("/health")).status_code == 200
            assert (await client.get("/")).status_code == 200
            assert (await client.get("/public/key.svg")).status_code == 200
            assert (await client.get("/account/api-keys")).status_code == 401
            assert (await client.post("/login", data={"username": email, "password": password})).status_code == 200
            assert (await client.get("/user")).json()["identifier"] == email
            settings = await client.get("/project/settings")
            assert settings.status_code == 200
            assert "/account/api-keys" in settings.text and "Chiavi API" in settings.text
            assert (await client.get("/account/api-keys")).status_code == 200
            # The stock socket.io path still performs an Engine.IO handshake.
            socket = await client.get("/ws/socket.io/", params={"EIO": 4, "transport": "polling"})
            assert socket.status_code == 200 and socket.text.startswith("0")
            headers = {"Origin": base}
            internal = {"Authorization": f"Bearer {secret}"}
            tokens = []
            for name in ("Inspector", "Other host"):
                response = await client.post("/account/api-keys", headers=headers, data={"name": name, "days": 90})
                assert response.status_code == 200
                token = re.search(r"pap_mcp_[A-Za-z0-9_-]{43}", response.text).group()
                tokens.append(token)
            listed = await client.get("/account/api-keys")
            assert all(token not in listed.text for token in tokens)
            assert "Inspector" in listed.text and "Other host" in listed.text
            path = "/internal/mcp/authorize"
            digests = [hashlib.sha256(token.encode()).hexdigest() for token in tokens]
            for digest in digests:
                assert (await client.post(path, headers=internal, json={"digest": digest, "consume": False})).status_code == 200
            # One quota shared by both keys (test server hourly limit is 2).
            for digest in digests:
                assert (await client.post(path, headers=internal, json={"digest": digest, "consume": True})).status_code == 200
            assert (await client.post(path, headers=internal, json={"digest": digests[0], "consume": True})).status_code == 429
            listed = await client.get("/account/api-keys")
            # Key IDs are non-secret, owner-scoped; revocation blocks new authorization.
            revoke_path = re.search(r"/account/api-keys/[0-9a-f-]+/revoke", listed.text).group()
            assert (await client.post(revoke_path, headers=headers)).status_code == 303
            results = [(await client.post(path, headers=internal,
                                          json={"digest": digest, "consume": False})).status_code for digest in digests]
            assert sorted(results) == [200, 401]
    finally:
        await layer.execute_sql("DELETE FROM users WHERE identifier = :identifier", {"identifier": email})
        await layer.close()
