"""Exercise the actual shared runtime with the native consumer's locked dependencies."""

import pytest
from chat_core.application import is_visible_token
from chat_core.graph import reset_graph
from chat_core.models import ChatMessage, ChatPreferences

from prete_chat import runner


@pytest.fixture
def test_mode_graph(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "true")
    reset_graph()
    yield
    reset_graph()


async def test_native_runner_streams_real_graph_with_state_updates(test_mode_graph):
    """The graph and its native events must work under the prete-chat lock."""
    visible: list[str] = []
    states: list[dict] = []

    async for chunk, metadata in runner.stream_chat(
        [ChatMessage(role="user", content="Ciao")],
        session_id="native-test-thread",
        preferences=ChatPreferences(tone="conversational"),
        on_state_update=states.append,
    ):
        if is_visible_token(chunk, metadata):
            visible.append(chunk.content)

    assert "".join(visible) == "Test response from mock LLM"
    assert states
    assert states[-1]["messages"][-1].content == "Test response from mock LLM"
    assert states[-1]["session_id"] == "native-test-thread"
    assert states[-1]["preference_overrides"] == {"tone": "conversational"}
