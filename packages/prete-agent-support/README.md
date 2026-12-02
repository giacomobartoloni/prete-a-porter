# prete-agent-support

Shared application support for Prête-à-Porter, not an implementation of the
Agent-to-Agent protocol. The official `a2a-sdk[fastapi]==1.3.1` owns the A2A
1.0 wire models, JSON-RPC binding, client, server routes and Agent Cards.

- `auth.py`: fail-closed shared service Basic Auth configuration.
- `sdk_server.py`: compose SDK routes, app lifespan, authentication and health.
- `sdk_messages.py`: native structured data parts and direct-message outcome checks.
- `retention.py`: bounded terminal task snapshots over the SDK's in-memory store.
- `tls.py`: explicit certificate configuration and verified private CA trust.
- `llm.py`: shared provider configuration; optional Anthropic, Google and OpenAI extras.

Domain validation and agent execution stay in each specialist. The supervisor
owns configured endpoint trust and calls the official SDK client. No custom RPC
method dispatch, retry transport, protocol model or compatibility server remains.
See [ADR-011](../../docs/adr/0011-official-a2a-sdk.md) and [AGENTS.md](../../AGENTS.md).

Run the unit suite with `uv sync --locked --extra dev` and
`uv run --locked pytest -v`.
