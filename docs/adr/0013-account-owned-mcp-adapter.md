# ADR-013: Separate the MCP adapter and keep credentials with prete-chat

- Date: 2026-12-09
- Status: Proposed (PR #26)
- Related: ADR-009, ADR-010, ADR-012

## Context

The initial PR #26 prototype mounted a local MCP endpoint on the legacy HTTP
adapter with a single shared key. Account-owned keys and shared quota require
the native UI's identity boundary. Chainlit 2.12.0 requires MCP SDK 1.x
(`>=1.28.1,<2.0.0`); the qualified server uses official SDK 2.3.0.
Chainlit's own `/mcp` endpoint serves its client role.

## Decision

Use an optional `prete-mcp` application importing chat-core in-process, with
no dependency on either chat adapter. Restore chat-orchestrator to its original
scope. prete-chat remains the only account/credential authority; a separate
PostgreSQL key table references users and stores only verifiers. A small opt-in
FastAPI host mounts the pinned Chainlit app at root, exposes a local authenticated
account page and a service-authenticated private authorization endpoint. Reuse
the current native quota for admitted calls. No new identity service, shared
DB credentials, framework hierarchy, distributed quota, public OAuth or history.

The local overlay publishes MCP on loopback only, uses a separate service
secret on a trusted local network and blocks management/internal paths at the
public proxy. These restrictions do not establish production TLS or MCP OAuth
conformance. Keep default CLI and topology, existing core and A2A unchanged.

## Alternatives and consequences

Mounting the MCP server inside Chainlit conflicts with SDK versions; forcing
dependencies or changing to a fork is not justified. Keeping MCP inside the
legacy orchestrator would couple different exposure and security policies.
Separate deployment adds one optional image/lock, one internal auth boundary
and two short checks per admitted call. No automatic retries. Future upstream
SDK compatibility can prompt reassessment, not automatic consolidation.
Independent host, security, cancellation and remote TLS/OAuth gates remain.
