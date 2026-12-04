# Encrypted inter-agent transport

A2A 1.0 production communication requires HTTPS. The base Compose file is a
local HTTP development profile. Public Caddy TLS is a separate boundary.
This overlay configures TLS directly in the existing specialist Uvicorn
servers, without a new service, and verifies certificates in every A2A client.
It is not a certificate issuer or secret manager.

## Operator-owned material

Set `A2A_TLS_DIR` to an absolute, protected directory outside the repository:

| File | Purpose |
|---|---|
| `ca.crt` | Trusted CA certificate(s), not the CA private key |
| `liturgy.crt` / `liturgy.key` | Certificate chain and private key; DNS SAN `liturgy-agent` |
| `homily.crt` / `homily.key` | Certificate chain and private key; DNS SAN `homily-agent` |

Use appropriate file permissions, expiry monitoring and a renewal plan.
Only each specialist receives its own key, read-only. Clients receive the CA
certificate only. Do not copy CA private keys into containers or commit keys.
Do not reuse the short-lived CI certificates. Provision actual trust material
before deployment; no deployed certificates have been inspected.

## Compose configuration

From the repository root, render and review the merged configuration locally
without sharing its secret environment values:

```bash
docker compose -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml config --quiet
```

The single overlay configures HTTPS endpoints and the private CA for both
`prete-chat` (which imports the supervisor in-process) and the separate
`chat-orchestrator` service, plus TLS servers for both specialists.

After the release and operator review gates, use the same two-file set and a
single approved `IMAGE_TAG` to start the services. Do not mix old and new wire versions.
The TLS health probes verify the advertised DNS hostname and trust root.
Keep the existing loopback host bindings/firewall. Host-side access by localhost
will fail hostname verification unless the certificate explicitly covers that
name; do not use insecure curl flags or switch to HTTP to bypass a mismatch.
Run SDK smoke tests from a client on the internal network.

## Renewal and CA rotation

Renew a specialist certificate with the same DNS SAN and a chain rooted in the
currently trusted CA. Validate the new certificate and matching private key
before replacing the mounted files. Recreate that specialist so Docker refreshes
the file bind mounts and Uvicorn loads the new key pair:

```bash
docker compose -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  up -d --no-deps --force-recreate liturgy-agent
```

Use `homily-agent` when renewing its certificate. Confirm the TLS-aware health
probe passes, then make an authenticated SDK request from both `prete-chat` and
`chat-orchestrator`. Keep each key private to its own agent.

For CA rotation, use an overlap so every consumer trusts both issuers during the
change:

1. Add the new CA to `ca.crt` while retaining the old CA. Replace the mounted
   bundle and recreate both agents and both supervisor consumers so every
   container sees the same trust bundle.
2. Replace both specialist certificate/key pairs with certificates issued by
   the new CA. Recreate both agents, then verify their health probes and
   authenticated SDK requests through both supervisors.
3. Remove the old CA from `ca.crt` and recreate the four services again. Verify
   the same probes and requests before considering the rotation complete.

Schedule the recreations as a maintenance window: bind-mounted certificate files
are read at process start, and this stack does not hot-reload certificates. If a
certificate or trust bundle is replaced by atomic rename, recreate the affected
container so Docker binds the new file. Never use an HTTP endpoint as a fallback
during renewal. The disposable TLS qualification rehearses this sequence with
synthetic certificates only; production certificate issuance and rotation remain
operator responsibilities.

## Host configuration

For each agent set `AGENT_URL=https://<hostname>:<port>`,
`A2A_TLS_CERT_FILE`, `A2A_TLS_KEY_FILE`. For clients configure exact matching
`A2A_LITURGY_URL` / `A2A_HOMILY_URL` and `A2A_TLS_CA_FILE` for a private CA.
Public CA endpoints use HTTPX's normal certificate validation. Configuring
a private CA with an HTTP endpoint fails before sending credentials.

No live production deployment or real provider call is needed for the
deterministic TLS test. A successful CI handshake does not establish
production certificate provisioning, network policy or rotation.
