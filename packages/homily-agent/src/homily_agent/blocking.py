"""Keep synchronous local work owned until its thread actually exits."""

import asyncio
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


async def run_blocking(function: Callable[..., T], *args) -> T:
    """Cancellation stops downstream work but cannot kill a Python thread.

    Wait for the worker before releasing the owning request's capacity slot.
    """
    worker = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        try:
            await asyncio.shield(worker)
        except Exception:
            pass
        raise
