"""Real PostgreSQL key constraints and account isolation (opt-in CI)."""

import asyncio
import hashlib
import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from prete_chat.api_keys import KeyStore

pytestmark = pytest.mark.skipif(os.getenv("MCP_POSTGRES_TEST") != "true", reason="requires PostgreSQL fixture")


@pytest.mark.asyncio
async def test_key_lifecycle_and_concurrent_cap():
    engine = create_async_engine(os.environ["DATABASE_URL"], hide_parameters=True)
    store = KeyStore(engine)
    owner, other = uuid4(), uuid4()
    email, other_email = f"{owner}@example.test", f"{other}@example.test"
    async with engine.begin() as conn:
        for uid, identifier in ((owner, email), (other, other_email)):
            await conn.execute(text("""INSERT INTO users (id, identifier, metadata, "createdAt")
                                    VALUES (:id, :identifier, '{}'::jsonb, 'fixture')"""),
                               {"id": uid, "identifier": identifier})
    try:
        assert await store.account(email) == owner
        token = await store.create(owner, "<Inspector>", 90)
        assert token
        digest = hashlib.sha256(token.encode()).hexdigest()
        assert await store.authenticate(digest) == email
        rows = await store.list_keys(owner)
        assert len(rows) == 1 and rows[0]["last_used_at"] is None
        assert digest not in str(rows) and token not in str(rows)
        assert await store.list_keys(other) == []
        assert not await store.revoke(other, rows[0]["id"])
        assert await store.authenticate(digest, record_use=True) == email
        assert (await store.list_keys(owner))[0]["last_used_at"] is not None
        await asyncio.gather(*(store.create(owner, f"key-{i}", 90) for i in range(10)))
        # Concurrent conflicts may lose slots, but never exceed the bound.
        for _ in range(5 - len(await store.list_keys(owner))):
            assert await store.create(owner, "fill", 90)
        assert len(await store.list_keys(owner)) == 5
        assert await store.create(owner, "sixth", 90) is None
        assert await store.revoke(owner, rows[0]["id"])
        assert await store.authenticate(digest) is None
        replacement = await store.create(owner, "replacement", 30)
        assert replacement
        replacement_hash = hashlib.sha256(replacement.encode()).hexdigest()
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE mcp_api_keys SET expires_at = now() WHERE key_hash = :digest"),
                               {"digest": replacement_hash})
        assert await store.authenticate(replacement_hash) is None
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": owner})
        assert await store.list_keys(owner) == []
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM users WHERE id IN (:owner, :other)"), {"owner": owner, "other": other})
        await engine.dispose()
