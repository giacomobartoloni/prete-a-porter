# ADR-011: Adopt the official A2A 1.0 Python SDK

- Date: 2026-11-30
- Status: Accepted for implementation on the migration branch; release pending
- Related: ADR-001 (A2A over MCP), ADR-002 (HTTP-only transport), PR #16

## Context

The original hand-written JSON-RPC stack was an educational experiment.
It duplicated client, server, transport and wire models and used custom
operation RPCs and JSON-in-text messages. A2A 1.0 now provides standard
protocol models and SDK facilities. Both specialists have been migrated
and exercised in deterministic TCP integration tests (P1b/P1c).

## Decision

Use the official `a2a-sdk[fastapi]==1.3.1`, which implements A2A 1.0 over
JSON-RPC 2.0, with standard Agent Cards and native structured direct Message
outcomes. Keep the existing supervisor tool calling, domain operations and
graph topology.
Do not add a generic gateway hierarchy, queue, persistence, SDK framework
above the SDK or dual-wire compatibility. The original protocol source and
tests remain in Git history at the pre-migration base `3b64e10`.

Rename the existing shared package to `prete-agent-support` (not a second
package). Retain only application-specific Basic Auth and endpoint trust,
message/result checks, SDK app composition, bounded terminal retention
and provider configuration. Domain request validation belongs to each
specialist. Independent raw consumers remain in `contracts/`.

Use direct outcomes, including expected domain errors. No asynchronous
job API, streaming or push notification capability is advertised. Unexpected
executor failures are sanitized SDK errors and bounded terminal snapshots
(600s lazy TTL, 128 snapshots, 8 MiB serialized cap per process).
The SDK owns task storage, filters and protocol errors.

The configured Basic Auth username is the SDK service principal and task owner.
Both supervisor consumers share this principal; the system does not propagate
human or per-supervisor identities into A2A task ownership.

Homily uses native asynchronous model calls, zero provider retries, at most
two composition attempts and a server-owned deadline five seconds below the
default 110s client budget. Four concurrent admitted operations is an initial
per-process limit; excess requests fail without queueing. A synchronous
retrieval worker retains capacity until it exits. Local cancellation does not
establish remote provider compute/billing cancellation. This is not a new
latency SLA or theological validation.

## Alternatives and consequences

- Keep the custom stack: preserves educational implementation at the cost of
  maintenance, nonstandard wire semantics and duplicate protocol tests.
- Replace the supervisor or adopt a larger agent framework: changes established
  boundaries without a demonstrated benefit.
- Use standard durable Tasks for every request: adds lifecycle and retention
  complexity without a current polling/resume requirement.

Official SDK adoption reduces protocol ownership, not the need for domain
validation and security. Direct messages do not provide remote CancelTask
for successful one-shot work. The wire change and package rename are breaking
for old internal clients; no external compatibility contract has been verified.
Clients must use the exact configured Agent Card interface; arbitrary
redirects and cross-origin credential forwarding are forbidden.

## Production encryption and release gate

[A2A 1.0 §7.1](https://a2a-protocol.org/v1.0.0/specification/#71-protocol-security)
requires encrypted production communication. The existing public Caddy TLS
terminates browser traffic; the base Compose bridge uses cleartext Basic Auth
and is not a conformant production A2A transport. Loopback host port bindings
reduce exposure but do not encrypt the Docker bridge. Deploy only with verified
HTTPS between the supervisor (including the native UI) and specialists.
Use the [consolidated TLS Compose overlay](../../deploy/a2a-tls/README.md): direct
Uvicorn TLS and explicit private CA verification through HTTPX. No new service
or insecure verification bypass. The same overlay configures both the native UI
and the separate orchestrator with HTTPS endpoints and the trusted CA.
Do not claim production conformance without actual certificate provisioning,
trust validation and a deployment review. No access to actual production runtime was used.

## Verification and rollback

P1b/P1c fixture-backed CI used both real agents, official client, independent
wire consumers and intercepted provider adapters; see PR #16 for commit-specific
evidence. P2 final locks and builds, P3 independent SDK/TCK tests and production
encryption review must be recorded before merge/deploy. No new infrastructure
or paid provider call is required for deterministic verification.

Coordinate a cutover of both specialists, chat orchestrator and native UI
(which imports the supervisor in-process), with the same image tag. If rollback
is necessary, restore the previous known-good versions of all affected services
together. Do not mix the old and new wire contracts or delete persistent user
data. Keep the experimental history in Git; do not resurrect duplicate routes.
