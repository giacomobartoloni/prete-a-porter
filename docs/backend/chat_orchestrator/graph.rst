==================
Graph Construction
==================

The shared conversational graph lives in ``packages/chat-core`` and is
consumed in-process by both the HTTP/WebSocket adapter and the Chainlit
application. See ADR-012 for the package boundary.

.. autofunction:: chat_core.graph.create_graph
.. autofunction:: chat_core.graph.get_graph

The graph uses LangGraph's ``StateGraph`` with an agent node, a tools node,
conditional routing to the tools node or END, and an edge from tools back
to agent. It is compiled without a checkpointer. Each invocation receives
the conversation history from its caller; the graph does not persist it.

Application entry points
========================

.. autofunction:: chat_core.application.run_chat
.. autofunction:: chat_core.application.stream_chat

Both entry points apply a request timeout and a default recursion limit.
Streaming exposes native LangGraph message chunks and supports callbacks
and state updates. The adapters own identity, history, quota enforcement,
presentation and error rendering. The shared SQLite rate limiter is not
a conversation checkpointer.

For verification, see the repository's ``docs/verification-levels.md``
and the tests in ``packages/chat-core/tests`` and each consumer package.
