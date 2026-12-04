"""WebSocket message-loop quota regression."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import WebSocketDisconnect


class TestMessageLoopRateLimit:
    """_message_loop rate limiting via RateLimiter."""

    @pytest.fixture(autouse=True)
    async def _cleanup_rate_limiter(self, monkeypatch):
        monkeypatch.setenv("RATE_LIMIT_MESSAGES_PER_HOUR", "1")
        monkeypatch.setenv("RATE_LIMIT_MESSAGES_PER_DAY", "20")
        monkeypatch.setenv("RATE_LIMIT_DB_PATH", ":memory:")
        import chat_core.rate_limiter as routes_mod
        routes_mod._rate_limiter = None
        yield
        if routes_mod._rate_limiter is not None:
            await routes_mod._rate_limiter.close()
            routes_mod._rate_limiter = None

    @pytest.mark.asyncio
    async def test_rate_limited_message_returns_error(self, monkeypatch):

        ws = MagicMock()
        ws.receive_text = AsyncMock(side_effect=[
            json.dumps({"text": "msg 1"}),
            json.dumps({"text": "msg 2"}),
            WebSocketDisconnect(),
        ])
        ws.send_json = AsyncMock()
        monkeypatch.setattr(
            "chat_orchestrator.routes.run_chat",
            AsyncMock(return_value="ok"),
        )

        from chat_orchestrator.routes import _message_loop
        try:
            await _message_loop(ws, "session-1", "user-1", "corr-1")
        except WebSocketDisconnect:
            pass

        # msg 1 should succeed, msg 2 should be rate-limited
        assert ws.send_json.await_count == 2
        error_call = ws.send_json.await_args_list[1]
        payload = error_call[0][0]
        assert payload["type"] == "error"
        assert payload["code"] == "rate_limit_exceeded"
        assert payload["limits"]["hour"]["remaining"] == 0
        assert payload["limits"]["day"]["remaining"] == 19
