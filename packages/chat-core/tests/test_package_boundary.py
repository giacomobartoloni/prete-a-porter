"""The shared runtime must not require either application adapter."""

import ast
import importlib.util
import subprocess
import sys
from pathlib import Path

import chat_core


def test_no_adapter_imports():
    forbidden = {"chat_orchestrator", "prete_chat"}
    for path in Path(chat_core.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                assert not any(alias.name.split(".")[0] in forbidden for alias in node.names), path
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                assert (node.module or "").split(".")[0] not in forbidden, path


def test_core_installed_without_adapters():
    assert importlib.util.find_spec("chat_orchestrator") is None
    assert importlib.util.find_spec("prete_chat") is None
    from chat_core.application import run_chat, stream_chat
    from chat_core.models import ChatMessage

    assert callable(run_chat) and callable(stream_chat)
    assert ChatMessage(role="user", content="test").role == "user"


def test_import_does_not_initialize_runtime():
    """Import the library in a fresh process without network or database I/O."""
    script = """
import logging
from unittest.mock import patch

handlers = list(logging.getLogger().handlers)
with (
    patch("socket.socket.connect", side_effect=AssertionError("network on import")),
    patch("aiosqlite.connect", side_effect=AssertionError("database on import")),
):
    from chat_core import application, graph, rate_limiter
    assert graph._graph is None
    assert rate_limiter._rate_limiter is None
assert logging.getLogger().handlers == handlers
"""
    subprocess.run([sys.executable, "-c", script], check=True, timeout=30)
