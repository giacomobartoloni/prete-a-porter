# Prete-à-porter

**Prete-à-porter** is an AI-powered Catholic homily generator — born as a joke, looking for a provocative use case for AI, and turned into an excuse to learn agentic engineering, LLM interaction, agents, and RAG technologies. Drop in the Sunday Gospel, pick a tone, and get a pulpit-ready text in seconds. It is not a serious tool — it is a serious question dressed as provocation. What happens when we delegate to AI what by definition requires a human being? The homily theme is deliberately uncomfortable: a testbed to probe the limits of language models on the most human form of expression that exists: the homily.

It is also a multi-agent A2A (Agent-to-Agent) system with a shared orchestration core, coordinating specialized agents for liturgical data retrieval and homily generation through replaceable chat shells and a native Chainlit UI.

## What you'll learn

This project started as a way to force a conversation about architecture instead of just wiring up APIs. If you go through the code, here is what you will run into:

**How to design an inter-agent protocol, then adopt a standard implementation.** The original educational JSON-RPC stack remains in Git history. The current migration uses the official A2A 1.0 Python SDK for wire models, transport, client and server, keeping only application-specific policies and domain contracts. See [ADR-011](docs/adr/0011-official-a2a-sdk.md).

**Two LangGraph patterns and a deterministic specialist.** The chat orchestrator runs a ReAct loop — call the LLM, pick a tool, execute, repeat. The homily agent uses intent routing to generate, refine, or adjust-tone. Liturgy handles structured A2A requests using ordinary async Python: validate, retrieve, cache, return. An A2A agent does not need an LLM or a graph when deterministic code already solves its task.

**RAG without cloud dependencies.** ChromaDB and sentence-transformers locally. No Pinecone, no OpenAI embeddings. The pipeline is straightforward — parse documents, chunk them, embed them, store them, retrieve them — but it is all self-contained. If you have only used managed vector stores, this shows you what happens underneath.

**An LLM abstraction that actually switches providers.** The factory picks the first available API key — Anthropic, Google, or OpenAI — and supports OpenAI-compatible endpoints (Fireworks, Groq, Ollama) without code changes. Swap providers by changing one environment variable.

**Testing strategies for agentic systems.** Mock LLMs via `TEST_MODE`, checkpointer test doubles, Playwright browser tests for WebSocket auth, contract tests against explicitly started real agent processes that verify the protocol end to end.

**Honest documentation.** Alongside the code, AGENTS.md does not just describe the system — it documents active bugs, architecture decisions with rationale and trade-offs, and links to a full code review report with 39 findings. The contract JSON files are checked against independent consumer models and live agent responses. If you are used to polished demo projects, this one leaves the scaffolding visible.

## Architecture

```text
Production (default Compose stack)
  https://chat.prete-a-porter.dev
             │ Caddy → prete-chat (host 3000, container 8000)
             │ in-process application seam
             ▼
  chat_core.application
             │ A2A JSON-RPC / Basic Auth
             ▼
       Liturgy / Homily agents

Local development / rollback clients (--profile dev)
  OpenWebUI :3001 ─┐
  LibreChat :3002 ─┼─ OpenAI-compatible /v1 ─┐
  Next.js :3003 ───┘ WebSocket + JWT         ▼
                                      Chat Orchestrator :8000
```

The default Compose topology starts prete-chat as the production UI. Caddy
routes `chat.prete-a-porter.dev` to it; direct local access is available at
`http://localhost:3000`. The base Compose file uses HTTP between agents for
local and CI use. Production A2A traffic requires the consolidated TLS overlay
described in the [deployment runbook](deploy/chainlit/README.md). OpenWebUI,
LibreChat, and the legacy Next.js frontend remain local development or rollback
clients with separate data stores. The orchestrator core is **stateless**:
callers supply conversation history and no checkpointer exists.

## Prerequisites

- [Docker](https://docs.docker.com/get-docker/) (version 20.10 or later)
- [Docker Compose](https://docs.docker.com/compose/install/) (version 2.0 or later)

## Quick Start

```bash
# 1. Clone and enter the project
git clone https://github.com/giacomobartoloni/prete-a-porter.git
cd prete-a-porter

# 2. Copy environment template and configure required values before startup
cp .env.example .env
# Edit .env privately; see the required variables below.

# 3. Create the persistent data directory
mkdir -p data

# 4. Start the production stack after provisioning A2A_TLS_DIR as documented
docker compose \
  -f docker-compose.yml \
  -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  up -d --build

# 5. Check readiness of the production UI (and API for alternative clients)
curl --fail --retry 30 --retry-connrefused --retry-delay 2 http://localhost:3000/health
curl --fail http://localhost:8000/health
```

Open **https://chat.prete-a-porter.dev** when the hostname points to this server
and ports 80/443 are reachable. For direct local access, open
**http://localhost:3000**. Copy `.env.example` to the ignored `.env`; keep
runtime credentials there. For the public deployment set
`CHAINLIT_URL=https://chat.prete-a-porter.dev` before startup; local development
uses `http://localhost:3000`.

### Required in `.env`

| Variable | Why |
|---|---|
| one of `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `OPENAI_API_KEY` | Supervisor and Homily need a model; Liturgy does not. The factory picks the first one set, in that order. |
| `OPENAI_BASE_URL`, `OPENAI_MODEL_NAME` | Only when using `OPENAI_API_KEY`, including OpenAI-compatible providers. The model name must exist in that provider's catalogue. |
| `ORCHESTRATOR_API_KEY` | Bearer key required for `/v1/*`; leaving it unset is a deployment misconfiguration and authenticated requests fail loudly. |
| `A2A_BASIC_AUTH_USERNAME` / `_PASSWORD` | Inter-agent HTTP Basic Auth. |
| `A2A_TLS_DIR` | Absolute directory containing the CA and specialist certificates for production A2A HTTPS. |
| `PRETE_CHAT_DB_PASSWORD` | Password for prete-chat's PostgreSQL database. |
| `CHAINLIT_AUTH_SECRET` | Signs prete-chat session cookies; generate a random value. |

Generate secrets for the default stack with:

```bash
openssl rand -hex 32   # ORCHESTRATOR_API_KEY, CHAINLIT_AUTH_SECRET
openssl rand -hex 24   # PRETE_CHAT_DB_PASSWORD, A2A_BASIC_AUTH_PASSWORD
```

`.env.example` carries safe placeholders for all of them. Note that
`ORCHESTRATOR_API_KEY` must **not** be named `OPENAI_API_KEY`: that name is the
upstream provider key, and reusing it breaks provider selection.

### Verify the stack

```bash
curl -s localhost:8000/health                                   # {"status":"ok",...}
curl -s -o /dev/null -w '%{http_code}\n' localhost:8000/v1/models   # 401, as expected
KEY=$(awk -F= '/^ORCHESTRATOR_API_KEY=/{print $2}' .env)
curl -s -H "Authorization: Bearer $KEY" localhost:8000/v1/models    # the model card
```

If a chat request returns `500`, the message is deliberate and Italian. The cause is
in the orchestrator's logs:

```bash
docker compose logs chat-orchestrator --tail=40 | grep -iE "error|exception"
```

The most common one is a provider-side failure — an expired key, a suspended billing
account, or a model name absent from the catalogue. `GET {OPENAI_BASE_URL}/models`
with the same key distinguishes them.

For an existing deployment, follow the [production cutover and rollback runbook](deploy/chainlit/README.md#production-cutover-and-rollback) before switching the public route.

### Local development and rollback clients

The alternatives below are for local development or rollback evaluation. With
the default production stack running, Caddy continues to route
`chat.prete-a-porter.dev` to prete-chat.

For OpenWebUI (`3001`) and the legacy Next.js frontend (`3003`), run:

```bash
docker compose --profile dev \
  -f docker-compose.yml \
  -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  up -d --build frontend openwebui
```

This starts these two local clients and their dependencies. A2A Inspector has a
separate `debug` profile, image build, and start command in the section below.

For LibreChat, add its `dev` profile overlay:

```bash
docker compose --profile dev \
  -f docker-compose.yml \
  -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  -f deploy/librechat/docker-compose.librechat.yml \
  up -d --build librechat
```

With the default stack running, this adds LibreChat and its MongoDB dependency.
For the legacy Next.js and OpenWebUI clients, generate `WS_JWT_SECRET`,
`AUTH_SECRET`, and `WEBUI_SECRET_KEY` in `.env` as described in `.env.example`.

OpenWebUI is at **http://localhost:3001**, LibreChat at **http://localhost:3002**,
and the legacy frontend at **http://localhost:3003**. See the
[Chainlit operations guide](deploy/chainlit/README.md) and
[LibreChat deployment guide](deploy/librechat/README.md) for account setup and
their separate persistence. The native UI remains at `http://localhost:3000`.

### Stopping

```bash
docker compose \
  -f docker-compose.yml \
  -f deploy/a2a-tls/docker-compose.a2a-tls.yml \
  down                         # stop services and retain persistent data
```

Chainlit owns new production accounts and conversation history in PostgreSQL.
Legacy SQLite data remains in place; startup does not migrate accounts or
conversations into Chainlit. Plain `docker compose down` retains the Chainlit
database volume and legacy frontend data. Do not use `docker compose down -v`
or `docker compose down -v --rmi all` as routine cleanup: they remove named
persistent volumes, including user data. Back up both stores and make an
explicit decision to discard their contents before removing any such volume.

## Interfaces

Each interface owns its own accounts and conversation persistence. The
production entry point is prete-chat; the other clients are local development
or rollback options and do not share or migrate account/history data.

| Interface | Local URL | Runtime path | Persistence / Auth | Deployment |
|---|---|---|---|---|
| Chainlit / prete-chat | **https://chat.prete-a-porter.dev** (local: **http://localhost:3000**) | in-process `chat_core.application` | Chainlit password auth or invited Google login + PostgreSQL | default production stack |
| OpenWebUI | **http://localhost:3001** | `POST /v1/chat/completions` (SSE) | OpenWebUI-owned; runtime bearer key | `--profile dev` |
| LibreChat | **http://localhost:3002** | `POST /v1/chat/completions` (SSE) | LibreChat + MongoDB; runtime bearer key | `--profile dev` overlay |
| Next.js chat | **http://localhost:3003** | `WS /ws/chat/{session_id}` | NextAuth + SQLite; 30 s `ws_ticket` JWT | `--profile dev`, legacy |

All alternative UI ports bind to loopback. Public traffic must pass through
Caddy; its only production chat route points to prete-chat.

OpenWebUI needs one manual step on first run: create the admin account, then select the
`prete-a-porter` model. The connection itself is preconfigured.

## Services

| Service | Port | Description | Dockerfile |
|---|---|---|---|
| prete-chat | 127.0.0.1:3000 → 8000 | Production Chainlit UI | `packages/prete-chat/Dockerfile` |
| prete-chat-db | internal only | Chainlit users and conversation history | `postgres:17.6-alpine` |
| openwebui | 127.0.0.1:3001 → 8080 | OpenWebUI local client (`dev` profile) | `ghcr.io/open-webui/open-webui:v0.13.0` |
| frontend | 127.0.0.1:3003 → 3000 | Legacy Next.js client (`dev` profile) | `frontend/Dockerfile` |
| chat-orchestrator | 8000 | WebSocket + OpenAI-compatible API, A2A coordinator | `packages/chat-orchestrator/Dockerfile` |
| liturgy-agent | 8001 | Liturgical data retrieval | `packages/liturgy-agent/Dockerfile` |
| homily-agent | 8002 | Homily generation (RAG) | `packages/homily-agent/Dockerfile` |
| caddy | 80, 443 | TLS reverse proxy (production) | `caddy:2-alpine` |
| a2a-inspector | 8080 | Optional A2A debug tool (`debug` profile; build separately) | External |

### Optional overlay services

| Service | Host binding | Description |
|---|---|---|
| `librechat` | 127.0.0.1:3002 → 3080 | OpenAI-compatible local client (`dev` profile overlay) |
| `librechat-mongodb` | internal only | LibreChat persistence |

## Environment Variables

See **Required in `.env`** above for the mandatory set, and [`.env.example`](.env.example)
for the complete template with provider examples.

The LLM provider is selected by the **first** key found, in this order:

```
ANTHROPIC_API_KEY -> GOOGLE_API_KEY -> OPENAI_API_KEY
```

Set exactly **one**. OpenAI-compatible providers (Fireworks, Groq, Together, Ollama,
vLLM) all use `OPENAI_API_KEY` plus `OPENAI_BASE_URL` and `OPENAI_MODEL_NAME`.

## Health Checks

All services expose `GET /health`, except the Next.js frontend, which has no such route:

```bash
curl http://localhost:8000/health       # chat-orchestrator
curl http://localhost:8001/health       # liturgy-agent (exempt from Basic Auth)
curl http://localhost:8002/health       # homily-agent (exempt from Basic Auth)
curl http://localhost:3000/health       # prete-chat
curl http://localhost:3001/health       # openwebui, with --profile dev
curl -o /dev/null -w '%{http_code}\n' http://localhost:3003/api/config   # legacy frontend: 200
```

## RAG Knowledge Base

The homily agent uses Retrieval-Augmented Generation (RAG) with a ChromaDB vector store backed by sentence-transformers embeddings. Two sources feed the knowledge base:

| Source | Format | Download |
|--------|--------|----------|
| **Bibbia CEI 2008** (Italian Bible) | HTML (75 books) | `support/download.sh` |
| **Catechismo della Chiesa Cattolica** (Catechism) | PDF | `support/download.sh` |

```bash
./support/download.sh
```

Run this **once** before first use. Then build the corpus — either locally
(`cd packages/homily-agent && uv sync --extras ml && uv run python scripts/ingest_corpus.py`)
or, for Docker deployments, through the one-off `rag-ingest` service:

```bash
mkdir -p data/chroma_db data/chroma_cache
docker compose build homily-agent
docker compose run --rm rag-ingest --reset
```

The corpus is persisted in `data/chroma_db/` and mounted into `homily-agent`
(see `docker-compose.yml`); `data/chroma_cache/` holds the ONNX embedding model
so both ingestion and retrieval use the same embedding function.

## Testing A2A Protocol

Export the complete `A2A_BASIC_AUTH_USERNAME` / `A2A_BASIC_AUTH_PASSWORD` pair.
These examples target local development; production A2A requires HTTPS with
verified server certificates. Use the [TLS Compose overlay](deploy/a2a-tls/README.md)
and review [ADR-011](docs/adr/0011-official-a2a-sdk.md) before release.

```bash
curl -fsS http://localhost:8001/health
curl -fsS http://localhost:8002/health
curl -fsS -u "$A2A_BASIC_AUTH_USERNAME:$A2A_BASIC_AUTH_PASSWORD" \
  http://localhost:8001/.well-known/agent-card.json

curl -fsS -u "$A2A_BASIC_AUTH_USERNAME:$A2A_BASIC_AUTH_PASSWORD" \
  -H 'Content-Type: application/json' -H 'A2A-Version: 1.0' \
  http://localhost:8001/ \
  -d '{"jsonrpc":"2.0","id":"readings-1","method":"SendMessage","params":{"message":{"messageId":"message-1","role":"ROLE_USER","parts":[{"data":{"operation":"get_readings","occasion":"mass","date":"2026-10-11"}}]}}}'
```

The response contains a native structured object in
`result.message.parts[0].data`. See [the fixture-backed contract workflow](contracts/README.md)
for independent raw JSON-RPC consumers and the real supervisor SDK client smoke
against both agents. A host SDK client must use the exact advertised URL; the
Docker internal service name is not interchangeable with localhost.

## Optional A2A Inspector

The upstream [A2A Inspector](https://github.com/a2aproject/a2a-inspector)
is an optional external debug tool, not required for normal startup. Its current
A2A 1.0/auth compatibility has not been verified by this migration. The Compose
service has no build instruction, so build its image separately before starting
it. With the default stack running, use the upstream repository from the project
root:

```bash
git clone https://github.com/a2aproject/a2a-inspector.git ../a2a-inspector
(cd ../a2a-inspector && docker build -t a2a-inspector .)
docker compose --profile debug up -d a2a-inspector
```

Do not disable service authentication or certificate verification to make the
Inspector work. Prefer the verified fixture-backed SDK/curl paths above.

## Local Development (without Docker)

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/). Run each subshell
below from the repository root. All A2A clients and servers need the same
complete credential pair:

```bash
export A2A_BASIC_AUTH_USERNAME=a2a-dev
export A2A_BASIC_AUTH_PASSWORD='replace-with-local-secret'
(cd packages/chat-core && uv sync --extra dev)
(cd packages/chat-orchestrator && uv sync --extra dev)

# Run tests
(cd packages/liturgy-agent && uv sync --extra dev && uv run pytest)

# Run an agent directly
(cd packages/homily-agent && uv sync && uv run python -m homily_agent.main --port 8002)
```

Missing or partial A2A credentials fail server startup. For development/debug
only, an explicit `A2A_ALLOW_UNAUTHENTICATED=true` enables unauthenticated
execution when both credentials are absent; partial pairs still fail.
For a complete isolated test stack with no external provider or upstream,
follow the [all-host fixture contract workflow](contracts/README.md#deterministic-fixture-backed-integration-all-host-processes).

## Troubleshooting

```bash
# View logs
docker compose logs -f

# Rebuild the production stack after code changes
docker compose -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml up --build

# Stop (keep data)
docker compose -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml down
```

Full cleanup is intentionally omitted here because `docker compose down -v --rmi all`
deletes persistent service volumes. Back up the Chainlit database and legacy
frontend data, and explicitly decide to discard them before removing any
persistent volume.

## Architecture Documentation

See [AGENTS.md](AGENTS.md) for the full architecture guide, data models, workflows, configuration reference, and known issues.

## License

GNU AGPLv3 — see [LICENSE](LICENSE) for details.
