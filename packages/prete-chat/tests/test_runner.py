"""Quota policy at the native shell boundary; no provider or database calls."""

from unittest.mock import AsyncMock

import pytest
from chat_orchestrator.rate_limiter import RateLimitResult

from prete_chat import config, runner


@pytest.mark.parametrize(
    "raw, expected",
    [("", set()), (" , A@Example.com , a@example.com, B@example.com ", {"a@example.com", "b@example.com"})],
)
def test_quota_exempt_emails_normalized(monkeypatch, raw, expected):
    monkeypatch.setenv("PRETE_CHAT_RATE_LIMIT_EXEMPT_EMAILS", raw)
    assert config.rate_limit_exempt_emails() == expected


@pytest.mark.parametrize("invalid", ["anonymous", "*@example.com", "example.com", "a b@example.com"])
def test_invalid_quota_exemptions_fail_startup(monkeypatch, invalid):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("PRETE_CHAT_RATE_LIMIT_EXEMPT_EMAILS", invalid)
    with pytest.raises(config.ConfigurationError, match="PRETE_CHAT_RATE_LIMIT_EXEMPT_EMAILS"):
        config.validate()


async def test_exempt_user_never_consumes_quota(monkeypatch):
    monkeypatch.setenv("PRETE_CHAT_RATE_LIMIT_EXEMPT_EMAILS", " Admin@Example.com ")
    get_limiter = AsyncMock()
    monkeypatch.setattr(runner, "get_rate_limiter", get_limiter)
    result = await runner.check_quota("ADMIN@example.com")
    assert result.ok
    get_limiter.assert_not_awaited()


@pytest.mark.parametrize(
    "allowlist, identity",
    [("", "admin@example.com"), ("admin@example.com", "other@example.com"), ("admin@example.com", "anonymous")],
)
async def test_non_exempt_user_uses_original_quota_key(monkeypatch, allowlist, identity):
    monkeypatch.setenv("PRETE_CHAT_RATE_LIMIT_EXEMPT_EMAILS", allowlist)
    expected = RateLimitResult(ok=False, limits={})
    limiter = AsyncMock()
    limiter.check_and_increment.return_value = expected
    get_limiter = AsyncMock(return_value=limiter)
    monkeypatch.setattr(runner, "get_rate_limiter", get_limiter)
    assert await runner.check_quota(identity) is expected
    get_limiter.assert_awaited_once_with()
    limiter.check_and_increment.assert_awaited_once_with(identity)
