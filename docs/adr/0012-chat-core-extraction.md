# ADR-012: Extract the shared conversational runtime

- Date: 2026-12-04
- Status: Proposed (implementation PR)
- Related: ADR-009, ADR-010, ADR-011

## Context

The native Chainlit app and the OpenAI-compatible FastAPI adapter already execute the same LangGraph runtime in-process. The Chainlit distribution currently depends on the entire orchestrator application and the shared application entry point imports an HTTP schema. Two existing consumers justify a package boundary.

## Decision

Extract `packages/chat-core` (`chat_core`) with shared message/preferences models, application functions, graph, context, tools, remote specialist calls and shared logging/quota helpers. Keep native LangGraph callbacks and streaming. Keep identity, transport conversion (including WebSocket role coercion), error rendering and persistence in the applications. Reuse prete-agent-support and the official A2A SDK. Both application packages depend on the core; the core does not depend on either application. Retain the package-local uv locks and existing service names, environment variables, ports, database paths and contracts.

## Alternatives and consequences

A subpackage would leave the deployment dependency; a separate service would add latency and failure modes. A third support distribution, generic gateway hierarchy, custom event protocol and workspace migration are not required. The extra package adds a lockfile and CI matrix entry. No schema migration or new image is required. Review the exact PR head with core/adapters, SDK/TLS, contracts, image builds and PostgreSQL auth checks before merge; deployment remains a separate operator action.
