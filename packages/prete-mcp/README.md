# prete-mcp

Experimental local-only MCP Streamable HTTP adapter for Prête-à-Porter.
Uses official Python SDK 2.3.0, directly imports chat-core and does not
depend on Chainlit or chat-orchestrator. Chainlit 2.12.0 remains pinned to MCP
SDK 1.x. prete-chat owns all accounts, credentials and its existing quota.
The local static bearer flow is not OAuth and is not qualified for public hosts.

## Local setup

Keep CHAINLIT_URL=http://localhost:3000 and use only a trusted local machine.
First start the normal local stack and apply the idempotent account schema to
existing PostgreSQL volumes:

```bash
docker compose exec -T prete-chat-db psql -v ON_ERROR_STOP=1 -U chainlit -d chainlit < deploy/chainlit/init.sql
export MCP_INTERNAL_KEY="$(openssl rand -hex 32)"
docker compose -f docker-compose.yml -f deploy/mcp/docker-compose.mcp.yml --profile mcp up --build -d prete-chat prete-mcp
```

Open http://localhost:3000, log in, select **Chiavi API** in the header or visit
http://localhost:3000/account/api-keys. Create a named personal key with expiry,
copy it once, and configure your MCP client for http://127.0.0.1:8004/mcp with
`Authorization: Bearer <personal-key>`. Never put keys in chat messages or commit
client configs. The service secret is separate and never used by MCP clients.
No raw key is persisted. Revoke a key to prevent subsequent requests; already
admitted work is not cancelled. A maximum of five unrevoked keys per account,
including expired keys, is enforced by PostgreSQL.

The public Caddy host denies management and internal paths. Do not combine this
overlay with a public deployment: private HTTP is only for a trusted local
network. There is no public MCP route. Future remote release requires TLS,
security review, OAuth/host qualification and separate operator approval.

## Tool contract

`chat` takes chronological alternating plaintext user/assistant history, ending
in a user message, plus optional typed preferences. One buffered core call,
structured `message.role/content` result and SDK text compatibility content.
Progress start/completion is not token streaming. No server-side history or
Chainlit structured context. Generated homilies require pastoral review.
Limits: 40 messages, 16k chars/message, 64k total, 256 KiB body, two concurrent
calls per process. Every request validates the credential through prete-chat;
valid admitted chat calls revalidate and consume the same native user quota.
No caller-supplied identity, no duplicate quota, no automatic retries.
Discovery/invalid input/overload do not consume quota. Last-used records an
authenticated chat admission attempt, including quota refusal.

## Rollback

With the overlay still selected, stop prete-mcp. Recreate prete-chat with only
the base Compose file to restore the stock Chainlit entrypoint. The added
schema is backward-compatible; retain rows and revoke keys as needed.
