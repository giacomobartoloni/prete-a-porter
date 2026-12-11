"""Account-owned MCP credentials; no plaintext tokens enter PostgreSQL."""

import hashlib
import secrets
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


def issue_token() -> tuple[str, str, str]:
    token = "pap_mcp_" + secrets.token_urlsafe(32)
    return token, hashlib.sha256(token.encode("ascii")).hexdigest(), token[:16]


class KeyStore:
    """Small SQL repository using the existing account database and its constraints."""

    def __init__(self, engine: AsyncEngine):
        self.engine = engine

    async def check_schema(self) -> None:
        async with self.engine.connect() as conn:
            await conn.execute(text("SELECT id FROM mcp_api_keys LIMIT 0"))

    async def account(self, identifier: str) -> UUID | None:
        async with self.engine.connect() as conn:
            return (await conn.execute(text("SELECT id FROM users WHERE identifier = :identifier"),
                                       {"identifier": identifier})).scalar_one_or_none()

    async def list_keys(self, user_id: UUID) -> list[dict]:
        async with self.engine.connect() as conn:
            rows = await conn.execute(text("""
                SELECT id, name, key_prefix, created_at, expires_at, last_used_at
                FROM mcp_api_keys WHERE user_id = :user_id AND revoked_at IS NULL
                ORDER BY created_at DESC
            """), {"user_id": user_id})
            return [dict(row) for row in rows.mappings()]

    async def create(self, user_id: UUID, name: str, days: int) -> str | None:
        token, digest, prefix = issue_token()
        # The partial unique index makes the cap race-safe. Concurrent creators
        # may conflict and retry manually, but never exceed five keys.
        async with self.engine.begin() as conn:
            result = await conn.execute(text("""
                INSERT INTO mcp_api_keys (id, user_id, slot, name, key_prefix, key_hash, expires_at)
                SELECT :id, :user_id, candidate.slot, :name, :prefix, :digest,
                       now() + make_interval(days => :days)
                FROM generate_series(1, 5) AS candidate(slot)
                WHERE NOT EXISTS (
                    SELECT 1 FROM mcp_api_keys k
                    WHERE k.user_id = :user_id AND k.slot = candidate.slot AND k.revoked_at IS NULL
                )
                ORDER BY candidate.slot LIMIT 1
                ON CONFLICT DO NOTHING
                RETURNING id
            """), {"id": uuid4(), "user_id": user_id, "name": name, "prefix": prefix,
                   "digest": digest, "days": days})
            return token if result.scalar_one_or_none() is not None else None

    async def revoke(self, user_id: UUID, key_id: UUID) -> bool:
        async with self.engine.begin() as conn:
            result = await conn.execute(text("""
                UPDATE mcp_api_keys SET revoked_at = now()
                WHERE id = :id AND user_id = :user_id AND revoked_at IS NULL RETURNING id
            """), {"id": key_id, "user_id": user_id})
            return result.scalar_one_or_none() is not None

    async def authenticate(self, digest: str, *, record_use: bool = False) -> str | None:
        # The account join is authoritative; deleted accounts cannot authenticate.
        async with self.engine.begin() as conn:
            if record_use:
                sql = """
                    UPDATE mcp_api_keys k SET last_used_at = now()
                    FROM users u WHERE u.id = k.user_id AND k.key_hash = :digest
                    AND k.revoked_at IS NULL AND k.expires_at > now()
                    RETURNING u.identifier
                """
            else:
                sql = """
                    SELECT u.identifier FROM mcp_api_keys k JOIN users u ON u.id = k.user_id
                    WHERE k.key_hash = :digest AND k.revoked_at IS NULL AND k.expires_at > now()
                """
            return (await conn.execute(text(sql), {"digest": digest})).scalar_one_or_none()
