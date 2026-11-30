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

For the native UI, include **both** overlays:

```bash
docker compose -f docker-compose.yml \
  -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  -f deploy/chainlit/docker-compose.chainlit.yml \
  -f deploy/chainlit/docker-compose.chainlit.a2a-tls.yml config --quiet
```

After the release and operator review gates, use the same file set and a single
approved `IMAGE_TAG` to start the services. Do not mix old and new wire versions.
The TLS health probes verify the advertised DNS hostname and trust root.
Keep the existing loopback host bindings/firewall. Host-side access by localhost
will fail hostname verification unless the certificate explicitly covers that
name; do not use insecure curl flags or switch to HTTP to bypass a mismatch.
Run SDK smoke tests from a client on the internal network.

## Host configuration

For each agent set `AGENT_URL=https://<hostname>:<port>`,
`A2A_TLS_CERT_FILE`, `A2A_TLS_KEY_FILE`. For clients configure exact matching
`A2A_LITURGY_URL` / `A2A_HOMILY_URL` and `A2A_TLS_CA_FILE` for a private CA.
Public CA endpoints use HTTPX's normal certificate validation. Configuring
a private CA with an HTTP endpoint fails before sending credentials.

No live production deployment or real provider call is needed for the
deterministic TLS test. A successful CI handshake does not establish
production certificate provisioning, network policy or rotation.
