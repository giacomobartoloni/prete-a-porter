# liturgy-agent

Deterministic liturgical data retrieval agent; no LLM or LangGraph runtime is required. Communicates via the official **A2A 1.0 Python SDK**.

## Endpoints and skills

A2A 1.0 JSON-RPC `SendMessage` at `POST /` uses native `parts[].data`.
Domain operations: `get_readings` (occasion and optional ISO date) and
`get_lectionary` (marriage, baptism or funeral). Read the Agent Card at
`GET /.well-known/agent-card.json`; `GET /health` is public. Task operations
use the SDK JSON-RPC binding, not custom REST routes.

## Quick Start

Configure both Basic Auth credentials; local HTTP is for development only.

```bash
uv sync --locked
uv run --locked python -m liturgy_agent.main --port 8001
```

```bash
curl -fsS -u "$A2A_BASIC_AUTH_USERNAME:$A2A_BASIC_AUTH_PASSWORD" \
  -H 'Content-Type: application/json' -H 'A2A-Version: 1.0' \
  http://localhost:8001/ \
  -d '{"jsonrpc":"2.0","id":"readings-1","method":"SendMessage","params":{"message":{"messageId":"message-1","role":"ROLE_USER","parts":[{"data":{"operation":"get_readings","occasion":"mass","date":"2026-10-11"}}]}}}'
curl -fsS http://localhost:8001/health
```

See [independent contracts](../../contracts/README.md) for the application schemas
and deterministic tests.

## Docker

```bash
docker compose up liturgy-agent
```

## Structure

- `src/liturgy_agent/main.py` — Entry point + A2A handler
- `src/liturgy_agent/agent.py` — LiturgyAgent class: retrieval, cache and validation
- `src/liturgy_agent/scrapers.py` — Web scraping (evangelizo.org)
- `src/liturgy_agent/cache.py` — SQLite cache
- `src/liturgy_agent/lectionaries/` — JSON lectionary data
