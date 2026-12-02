======================================
Introduction & Architecture
======================================

Prête-à-Porter is an open-source AI engineering experiment using Catholic
homily generation as a case study. Generated prose is not authoritative
religious guidance or a substitute for pastoral judgment.

See the canonical `AGENTS.md <../AGENTS.md>`_ for the current system,
boundaries, configuration and architecture decisions.

Core Components
===============

The LangGraph supervisor calls explicit tools. Liturgy retrieves daily readings
and ritual lectionaries with SQLite caching. Homily uses complete readings,
preferences and optional local theological retrieval to compose or revise prose.
Its validation is structural, not theological.

.. code-block:: text

    Replaceable chat shells --> OpenAI-compatible API --> supervisor
    Native Chainlit UI -------> application seam --------> supervisor
                                    |
                                    +--> official A2A SDK --> Liturgy
                                    +--> official A2A SDK --> Homily

A2A Boundary
============

Both specialists run as separate HTTP(S) services. The official SDK implements
A2A 1.0 JSON-RPC, Agent Cards and native structured messages; the shared
``prete-agent-support`` package contains only application integration policies.
The supervisor owns routing and endpoint trust; specialists own domain execution.
There is no stdio transport or custom RPC fallback. See
`ADR-011 <adr/0011-official-a2a-sdk.md>`_ and the
`contract suite <../contracts/README.md>`_.

Chat-facing SSE/WebSocket streaming is separate from A2A. A2A streaming and push
notifications are not advertised. The supervisor is stateless across requests;
the chat shell owns conversation history.

Deployment
==========

Development and production use the same service boundaries. The production
transport requires verified HTTPS; the local HTTP Compose path is for
development only. See :doc:`deployment` and the release gate in ADR-011.
