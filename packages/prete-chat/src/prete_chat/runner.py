"""Bridge to the chat core: the quota and streaming seam for ``chat-core``.

The adapter's execution seam lives here — quota counting and the streaming
entry point — so the rest of the service is plain Python and tests stub the core
in one place. The core never imports anything from this package.
"""

from chat_core.application import stream_chat
from chat_core.models import ChatMessage
from chat_core.rate_limiter import RateLimitResult, get_rate_limiter
from prete_chat.config import rate_limit_exempt_emails

__all__ = ["ChatMessage", "RateLimitResult", "check_quota", "stream_chat"]


async def check_quota(user_id: str) -> RateLimitResult:
    """Count one message against this shell's per-user quota unless exempt.

    The quota is per shell (its own SQLite file), matching the identity model
    OpenWebUI and LibreChat already have. Exempt identities bypass this shell's
    limiter entirely, so their requests do not consume quota.
    """
    if user_id.strip().lower() in rate_limit_exempt_emails():
        return RateLimitResult(ok=True, limits={})

    limiter = await get_rate_limiter()
    return await limiter.check_and_increment(user_id)
