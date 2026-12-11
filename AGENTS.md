# Prete-a-porter — Architecture Guide

> Canonical reference for the multi-agent system. All agent descriptions, protocols,
> data models, and workflows live here. Other documentation files reference this
> document rather than duplicating its content.

**Quick links:**
- [Full code review report](docs/code-review-report.html) (39 issues, May 2026)
- [Configuration template](.env.example)
- [Docker deployment](docker-compose.yml)

---

## 1. System Overview

**Prete-a-porter** is an AI-powered system that assists Catholic priests and deacons
in preparing liturgically accurate and pastorally effective homilies. It uses
autonomous agents that communicate via a standardized Agent-to-Agent (A2A) protocol
over HTTP JSON-RPC 2.0.

```
┌──────────────────────────────────────────────────────────────┐
│ Production UI (default Compose): prete-chat / Chainlit       │
│ Caddy: chat.prete-a-porter.dev → prete-chat:8000             │
│ Local / rollback clients (--profile dev):                    │
│ OpenWebUI :3001 │ LibreChat :3002 (overlay) │ Next.js :3003  │
└──────────────────────────┬───────────────────────────────────┘
                           │
              ┌────────────┴────────────┐
              │                         │
      in-process application     OpenAI-compatible HTTP / WS
          (prete-chat)               /v1 or /ws (JWT)
              │                         │
              └────────────┬────────────┘
                           ↓
┌──────────────────────────────────────────────────────────────┐
│                  CHAT ORCHESTRATOR AGENT                      │
│        Conversation management, workflow coordination         │
│        Shared LangGraph runtime + separate API adapter       │
│        packages/chat-core/src/chat_core/                       │
└──────────┬──────────────────────────────────┬────────────────┘
           │ A2A Protocol                     │ A2A Protocol
           │ (JSON-RPC 2.0 over HTTP)         │ (JSON-RPC 2.0 over HTTP)
           ↓                                  ↓
┌──────────────────────────┐  ┌──────────────────────────────┐
│    LITURGY AGENT         │  │  HOMILY GENERATION AGENT      │
│  Liturgical data retrieval│  │  Homily content generation   │
│  Deterministic retrieval │  │  LangGraph + RAG + ChromaDB  │
│  packages/liturgy-agent/ │  │  packages/homily-agent/       │
│  SQLite cache            │  │  sentence-transformers        │
└──────────────────────────┘  └──────────────────────────────┘
```

Chat shells own generic chat-product concerns (accounts, conversation
persistence, history, rendering). Prête-à-Porter owns the agent runtime
(orchestration, tools, A2A, RAG). OpenAI-compatible shells use `/v1/*` as their
boundary; prete-chat imports the shared application seam in-process. See the
client-boundary spec in `AgentWorklog` for the `/v1/*` contract.

**Production UI path (2026-11-27).** `packages/prete-chat` (Chainlit 2.12.0) is
the default Compose UI. Caddy routes `chat.prete-a-porter.dev` to its container
port 8000; direct local access uses host port 3000. prete-chat **imports
`chat_core.application` in-process** — it never speaks the OpenAI API —
and calls the agents over A2A. It owns new production accounts and conversation
history in its PostgreSQL database (`deploy/chainlit/`, ADR-009 and ADR-010).
The OpenWebUI, LibreChat, and legacy Next.js clients are local development or
rollback options, activated by the `dev` profile (LibreChat also needs its
overlay); their accounts and history are not migrated into Chainlit.

**Experimental MCP adapter.** `packages/prete-mcp` is an optional local-only
Streamable HTTP server (SDK 2.3.0) importing chat-core directly. It is not part
of the legacy orchestrator. `prete-chat` owns personal API keys in PostgreSQL,
validates them for MCP, and shares its existing per-account quota; the stock
Chainlit 2.12.0 runtime remains on SDK 1.x. The local overlay preserves loopback
bindings and denies public management/internal routes. See [ADR-013](docs/adr/0013-account-owned-mcp-adapter.md)
and [adapter README](packages/prete-mcp/README.md). No public MCP/OAuth release.

### Quality Goals

| Priority | Goal | Target | Verification |
|----------|------|--------|-------------|
| 1 | Correctness | Liturgical data matches the Roman Rite calendar | Integration tests per agent |
| 2 | Response time | Homily generation < 30s (90th percentile) | E2E performance tests |
| 3 | Event-loop safety | No blocking calls in async paths | mypy + code review |
| 4 | Provider independence | All 3 LLM providers work without code changes | CI with ANTHROPIC/GOOGLE/OPENAI keys |

### Technology Stack

| Layer | Technology | Location | Source Files |
|-------|-----------|----------|-------------|
| Frontend | Next.js 14 (App Router), React 18, TypeScript, Tailwind CSS | `frontend/` | 20+ TSX files |
| Chat Orchestrator | FastAPI | `packages/chat-orchestrator/` | HTTP/SSE/WebSocket adapter |
| Chat Core | LangGraph | `packages/chat-core/` | Shared in-process runtime |
| Chat Shells | OpenWebUI v0.13.0 and Next.js 14 (`dev` profile); LibreChat v0.8.7 (`dev` profile overlay) | `deploy/`, `docker-compose.yml`, `frontend/` | — |
| Native UI | Chainlit 2.12.0 + SQLAlchemy/PostgreSQL data layer | `packages/prete-chat/` | 12 Python |
| Liturgy Agent | BeautifulSoup, httpx, SQLite | `packages/liturgy-agent/` | Python + 3 JSON lectionaries |
| Homily Agent | LangGraph, ChromaDB, sentence-transformers | `packages/homily-agent/` | 7 Python + 4 RAG |
| A2A integration | Official A2A 1.0 SDK, JSON-RPC over HTTP(S) | `packages/prete-agent-support/` | Shared application policies |

---

## 2. Architecture Constraints

| Constraint | Motivation | Impact |
|-----------|-----------|--------|
| Python 3.12+ | Async/await, pattern matching, type hints | No Python 3.9 support |
| LangGraph | State machine orchestration | Supervisor and Homily use StateGraph without a persistent checkpointer |
| ChromaDB + sentence-transformers | Local RAG without cloud dependency | No Pinecone/OpenAI embeddings in production |
| PostgreSQL (frontend) + SQLite (agents) | Prisma ORM + local agent caching | Schema must be relational for frontend |
| HTTP-only transport | Microservices deployment | No stdio/gRPC transport implemented |
| Basic Auth for A2A | Inter-agent security | Credentials shared via A2A_BASIC_AUTH env vars |
| Client shells are replaceable | Avoid UI lock-in and duplicated product work | OpenAI-compatible shells use `/v1/*`; the supported Chainlit UI imports `chat_core.application` in-process. Other shells do not import orchestrator internals |

---

## 3. Agent-to-Agent (A2A) Protocol

The official Python SDK `a2a-sdk[fastapi]==1.3.1` implements A2A 1.0 JSON-RPC
over HTTP. [ADR-011](docs/adr/0011-official-a2a-sdk.md) records the replacement
of the original educational hand-written stack. This change is implemented on
the migration branch; deployment and independent conformance gates remain open.

`packages/prete-agent-support/` contains application policies only: Basic Auth,
native structured-message helpers, FastAPI SDK composition, terminal task
retention and the provider factory. The supervisor's `remote_agents.py`
resolves the trusted configured Agent Card and uses the SDK client. Each
specialist's `sdk.py` validates its own domain requests and adapts its existing
handler to an SDK AgentExecutor. LangGraph still owns orchestration and
specialist workflows, not the wire format.

### Endpoints and Agent Card

| Endpoint | Purpose |
|---|---|
| `POST /` | A2A 1.0 over JSON-RPC 2.0: `SendMessage`, `GetTask`, `ListTasks` and applicable standard operations |
| `GET /.well-known/agent-card.json` | SDK-generated Agent Card with one JSON-RPC 2.0 interface, skills, JSON modes and Basic Auth requirement |
| `GET /health` | Public liveness (not readiness of a real model/upstream) |

Use the `A2A-Version: 1.0` header. Streaming and push notifications are not
advertised. A2A is separate from the chat-facing OpenAI SSE and legacy WebSocket
boundaries. There is no legacy RPC fallback or stdio transport.

### Structured domain request

```json
{
  "jsonrpc": "2.0",
  "id": "request-1",
  "method": "SendMessage",
  "params": {
    "message": {
      "messageId": "message-1",
      "role": "ROLE_USER",
      "parts": [{"data": {"operation": "get_readings", "occasion": "mass", "date": "2026-10-11"}}]
    }
  }
}
```

The standard SDK result contains `result.message` with `role: ROLE_AGENT`,
one structured data part, and no task ID for direct outcomes. Application
data contracts are defined independently in [contracts/](contracts/README.md).
The domain operation discriminator is not a custom JSON-RPC method.

| Specialist | Domain operations |
|---|---|
| Liturgy | `get_readings`, `get_lectionary` |
| Homily | `generate`, `refine`, `adjust_tone` |

Expected invalid input, upstream rejection, deadline and (Homily) admission
exhaustion are structured application errors. Standard SDK protocol errors
cover malformed wire parameters and unknown RPC methods; unexpected execution
failures are sanitized internal errors. Direct replies do not retain tasks.
Terminal task snapshots (including unexpected failures) are bounded per process:
600s lazy TTL, at most 128 snapshots and 8 MiB serialized bytes. Active/resumable
tasks are not evicted by this policy. These are not RSS or ingress limits.

### Deadlines and security

Liturgy uses a 55s server deadline and 60s overall client budget. Homily uses
a default 105s server deadline, 110s client budget and four admitted operations
per process (no queue); the shared budget is `HOMILY_REQUEST_TIMEOUT_SECONDS`.
Native asynchronous provider requests default to 45s per attempt, no provider
retry, at most two composition attempts. A cancelled synchronous retrieval
retains its slot until the worker exits. No remote computation/billing
cancellation guarantee is made. No automatic A2A retry.

Normal A2A calls require a complete shared Basic Auth credential pair.
Partial pairs fail closed even with development opt-in. The client refuses
redirects and any card interface differing from the configured root URL.
The public health endpoint is exempt. The base Compose configuration uses
cleartext HTTP on the bridge and loopback host bindings; this is a development
configuration, not a conformant production transport. A2A 1.0 section 7.1
requires encrypted production communication. Use the [TLS Compose overlay](deploy/a2a-tls/README.md) with operator-provisioned
certificates and verified client trust. See ADR-011 for the release gate. The existing public Caddy TLS termination
does not encrypt internal A2A requests.

---

## 4. Chat Orchestrator Agent

**Location**: `packages/chat-core/src/chat_core/` (runtime), `packages/chat-orchestrator/src/chat_orchestrator/` (HTTP/SSE/WebSocket adapter)

Both application adapters depend on `chat-core`; the library never imports either adapter. No new service or transport is introduced. See [ADR-012](docs/adr/0012-chat-core-extraction.md).

### Role
Manages user conversations via WebSocket, coordinates specialized agents via the
A2A protocol, and guides the homily preparation workflow.

### Technology
- **Runtime**: Python 3.12+, async/await
- **Framework**: FastAPI + LangGraph
- **LLM**: Dynamic (Anthropic / Google / OpenAI — see `create_llm()`)
- **State**: stateless per request — the caller owns conversation history; no checkpointer
- **Pattern**: ReAct (Reasoning + Acting)

### API Endpoints

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/health` | none | Health check |
| `GET` | `/v1/models` | Bearer | Advertises the model `prete-a-porter` (OpenAI-compatible clients) |
| `POST` | `/v1/chat/completions` | Bearer | Chat completion, buffered or SSE |
| `WS` | `/ws/chat/{session_id}` | JWT `ws_ticket` | Real-time chat (transitional; the Next.js frontend still uses it) |

The `/v1/*` surface is **stateless**: every request carries its full message
history, and no checkpointer exists. `ORCHESTRATOR_API_KEY` is the bearer key and
must not be named `OPENAI_API_KEY`, which is the upstream provider key. Callers
are LibreChat, OpenWebUI, or any OpenAI-compatible SDK.

Per-user identity and the rate-limit key come from headers the client forwards:

| Header | Client | Used for |
|--------|--------|----------|
| `X-OpenWebUI-User-Id` / `X-User-ID` | OpenWebUI / LibreChat | Rate-limit key |
| `X-OpenWebUI-Chat-Id` / `X-Conversation-ID` | OpenWebUI / LibreChat | Thread correlation |
| `X-OpenWebUI-User-Email` / `X-User-Email` | either | Log correlation |
| `X-Message-ID` | LibreChat | Trace correlation |

The namespaced OpenWebUI names win when both families are present; missing values
degrade with a one-time warning (`anonymous` user, fresh thread id).
`CHAT_REQUEST_TIMEOUT_SECONDS` bounds every `/v1` request: buffered requests
return `504` on expiry, streams emit an in-band `timeout` error before `[DONE]`.

The `/ws/*` path and the Next.js frontend remain until the OpenWebUI cutover is
verified end to end; see `AgentWorklog` migration plan P6. Each WebSocket turn
uses `application.run_chat` and is bounded by `CHAT_REQUEST_TIMEOUT_SECONDS`.

### Architecture

```
Client shells (LibreChat / OpenWebUI / Next.js)
    │
    ├── POST /v1/chat/completions  (api/v1.py → api/messages.py)
    │        ↓
    └── WS /ws/chat/{session_id}   (routes.py)
             ↓
LangGraph (agent_node → tools_node → should_continue)
    ↓
A2A Client → liturgy-agent (HTTP) or homily-agent (HTTP)
    ↓
Response → OpenAI-shaped payload/SSE or WebSocket frame
```

Transport-independent by construction: both transports invoke the same compiled
graph, which holds no server-side conversation state.

### Tools

| Tool | File | Description |
|------|------|-------------|
| `get_current_date` | `tools.py:30` | Returns today's date |
| `calculate_date` | `tools.py:52` | Resolves natural language dates (e.g., "next Sunday") |
| `get_liturgical_readings` | `tools.py:146` | Fetches readings from Liturgy Agent via A2A |
| `get_liturgical_lectionary` | `tools.py:162` | Retrieves lectionary choices for special occasions |
| `request_homily_generation` | `tools.py:362` | Generates homily via Homily Agent A2A |
| `request_homily_refinement` | `tools.py:380` | Refines existing homily via Homily Agent A2A |

### Known Issues

- Both HTTP and legacy WebSocket execution use the shared application timeout.
  WebSocket timeout errors retain the error-frame contract and allow later turns.

---

## 5. Liturgy Agent

**Location**: `packages/liturgy-agent/src/liturgy_agent/`

### Role
Autonomous deterministic liturgical data retrieval and validation specialist. Receives structured dates and occasions from the supervisor, retrieves cached or upstream readings and serves ritual lectionaries. No model or graph is required.

### Technology
- **Runtime**: Python 3.12+, async/await
- **Execution**: deterministic async Python; no provider credentials or LangGraph
- **Scraping**: BeautifulSoup4 + lxml + httpx
- **Cache**: SQLite with configurable TTL (default 24h)
- **Protocol**: A2A 1.0 (JSON-RPC over HTTP(S))

### Modules

| Module | Path | Purpose |
|--------|------|---------|
| `state.py` | `liturgy_agent/state.py` | Pydantic models: `LiturgicalReading`, `Reading`, `LiturgicalMetadata` |
| `cache.py` | `liturgy_agent/cache.py` | SQLite caching with TTL expiration |
| `scrapers.py` | `liturgy_agent/scrapers.py` | `EvangelizeScraper` + `fetch_liturgical_data()` — Evangelizo.org API |
| `agent.py` | `liturgy_agent/agent.py` | `LiturgyAgent` — deterministic retrieval and validation |
| `main.py` | `liturgy_agent/main.py` | A2A server entry point |
| `sdk.py` | `liturgy_agent/sdk.py` | Domain request validation and SDK executor |

### Workflow

```
Incoming A2A Request (get_readings / get_lectionary)
    ↓
Parse Request (validate date + occasion)
    ↓
Data Retrieval (cache → evangelizo.org → lectionary JSON)
    ↓
Format Response (A2A JSON-RPC 2.0)
```

### Data Sources

| Source | Type | Content |
|--------|------|---------|
| SQLite Cache | Local database | Cached readings with configurable TTL |
| `evangelizo.org` | Web scraping | Daily Gospel readings, liturgical calendar |
| Lectionary JSON | `lectionaries/*.json` | Pre-loaded ritual readings (marriage, baptism, funeral) |

### Calendar / colour inference (bounded)

Sunday Mass requires a complete second reading; weekday Mass may omit it.
Marriage, baptism and funeral readings retain their ritual-specific selection.

Season and liturgical colour are inferred from the upstream `liturgic_title`
string (keyword matching) plus a small set of explicit feast exceptions
(e.g. Pentecost → Red). The A/B/C year cycle advances at First Advent Sunday
(Sunday on/before 3 December). This is **title-based and limited**: unsupported
feasts and local calendars are not certified as authoritative Roman Rite
metadata.

### Architecture Decisions

| ID | Decision | Rationale |
|----|----------|-----------|
| ADR-003 | SQLite over Redis | No distributed caching needed; single-instance agents |
| ADR-004 | Evangelizo only scraper | Vatican scraper was dead code (always returned same page); removed 2026-05-19 |

---

## 6. Homily Generation Agent

**Location**: `packages/homily-agent/src/homily_agent/`

### Role
Generates and revises Italian homilies using full scripture texts, preferences,
complete drafts and bounded theological context. Four-section structure and
explicit maximum word count are hard constraints. Approximate length guides one
correction; a complete eligible draft outside the preferred range carries
`data.length_warning`. Persistently invalid output returns `invalid_model_output`;
provider truncation returns `output_token_limit`. No placeholder template is returned. There is no
independent theological evaluation or citation-entailment certification.

The optional domain request `references` list uses the shared `SourceReference`
envelope (source identifier and bounded scalar locator coordinates). The
supervisor normalizes user intent during tool selection; the specialist validates
logical locators and maps them to metadata predicates. No prose reference regex
or model-generated database query is used. The existing caller-owned draft
context retains a selection on omitted/null refinement, replaces it on an
explicit list (including empty), and does not inherit it for new generation.
Direct A2A requests remain stateless. See the Homily Agent README for supported
coordinates and the contract definition for the request shape.

### Technology
- **Runtime**: Python 3.12+
- **Framework**: LangGraph (StateGraph)
- **Generation**: shared provider factory, bounded model calls, validated JSON sections and word count
- **Vector DB**: ChromaDB (local only)
- **Runtime embeddings**: Chroma ONNX MiniLM on CPU; the separate sentence-transformers helper does not configure this path
- **Protocol**: A2A 1.0 (JSON-RPC over HTTP(S))

### Modules

| Module | Path | Purpose |
|--------|------|---------|
| `state.py` | `homily_agent/state.py` | Pydantic models: `HomilyAgentState`, `UserPreferences`, `GeneratedHomily`, `HomilySection` |
| `agent.py` | `homily_agent/agent.py` | `HomilyAgent` — core logic: parse, generate, refine, validate, format |
| `graph.py` | `homily_agent/graph.py` | `create_homily_graph()` — LangGraph state machine |
| `generator.py` / `composition.py` | `homily_agent/` | Shared model factory, bounded context, full-draft rewrite, section/count validation |
| `main.py` | `homily_agent/main.py` | A2A server entry point |
| `sdk.py` | `homily_agent/sdk.py` | Domain request validation, admission and SDK executor |
| `blocking.py` | `homily_agent/blocking.py` | Own synchronous local work through cancellation |
| `rag/embeddings.py` | `homily_agent/rag/embeddings.py` | `EmbeddingService` — sentence-transformers wrapper |
| `rag/retrieval.py` | `homily_agent/rag/retrieval.py` | ChromaDB vector search, configurable top-k/min-similarity |
| `rag/bible_parser.py` | `homily_agent/rag/bible_parser.py` | `BibleParser` — HTML Bible verse parser |
| `rag/catechism_parser.py` | `homily_agent/rag/catechism_parser.py` | `CatechismParser` — PDF parser for Catechism |

### Workflow

```
Incoming A2A Request (generate / refine / adjust_tone)
 ↓
Parse Request (extract preferences, set defaults)
 ↓
RAG Retrieval (query theological knowledge base via ChromaDB)
 ↓
Context Assembly (full readings, bounded sources, preferences, existing draft)
 ↓
Model Composition (4 sections; one correction for invalid structure/length)
 ↓
Structural Completeness + hard maximum; preferred range (±15%)
 ↓
Format Response (A2A JSON-RPC 2.0)
```

Validation is **structural only**: missing or blank section content fails the
graph/handler. There is **no theological evaluation** step (no LLM accuracy or
doctrine checker).

### RAG Pipeline

```
Query (occasion + themes)
    ↓
Embedding (Chroma ONNX MiniLM / CPU)
    ↓
Vector Search (ChromaDB, top-k = RAG_TOP_K, min similarity = RAG_MIN_SIMILARITY)
    ↓
Retrieved Documents (theological sources)
    ↓
Context Assembly (for LLM prompt)
```

### User Preferences

| Parameter | Options | Default |
|-----------|---------|---------|
| `target_audience` | `adults`, `youth`, `children`, `mixed` | `adults` |
| `tone` | `formal`, `conversational`, `poetic`, `consolatory`, `celebratory` | `formal` |
| `length` | `short` (650 words), `medium` (1100), `long` (1600) | `medium` |
| `target_word_count` | Approximate integer target 50–3000; overrides length | `None` |
| `max_word_count` | Explicit hard maximum 50–3000 for the four section bodies; caps the target and tolerance | `None` |
| `instructions` | Full user request/revision constraints, at most 4000 characters | `None` |
| `themes` | Array of theme strings | `None` |
| `metaphors` | Array of metaphor strings | `None` |
| `analogies` | Array of analogy strings | `None` |
| `parables` | Array of parable strings | `None` |

### Architecture Decisions

| ID | Decision | Rationale |
|----|----------|-----------|
| ADR-005 | ChromaDB over Pinecone | Zero cloud dependency; single-instance agents; Pinecone not implemented |
| ADR-006 | sentence-transformers over OpenAI embeddings | Local execution, no API costs, consistent with ChromaDB local-only design |
| ADR-007 | Lazy initialization of RAG services | Avoid heavy ChromaDB + sentence-transformers load at import time; init on first request |

---

## 7. Data Models

### Agent States

The supervisor and Homily have LangGraph state models; Liturgy uses domain models directly:

| Agent | State Class | File |
|-------|------------|------|
| Chat Orchestrator | `ChatState` (extends `MessagesState`) | `chat-core/state.py` |
| Homily Agent | `HomilyAgentState` | `homily-agent/state.py:106` |

### LiturgicalDay

> This type is composed from `LiturgicalReading` + `LiturgicalMetadata` in both
> `liturgy-agent/state.py` and `homily-agent/state.py`. Both modules define
> identical models — this is a known duplication.

```python
class LiturgicalReading:
    date: str                          # ISO 8601 (YYYY-MM-DD)
    occasion: Literal["mass", "marriage", "baptism", "funeral"]
    metadata: LiturgicalMetadata       # season, color, year_cycle, sunday_or_weekday
    first_reading: Reading
    psalm: Reading
    second_reading: Optional[Reading]
    gospel: Reading
    alleluia_verse: Optional[Reading]  # liturgy-agent only
    cached_at: datetime                # liturgy-agent only
    source: str                        # "evangelizo.org", "lectionary", etc.
```

### Reading

```python
class Reading:
    reference: str                     # e.g. "Gn 1:1-5" (liturgy agent) or "Gen 1:1-5" (homily agent)
    text: str                          # Full text
    type: Literal["First", "Second", "Gospel", "Psalm", "Alleluia"]
```

> **Note:** Bible abbreviation conventions differ across agents. Liturgy agent uses
> `"Gn"` for Genesis (`agent.py:259`), homily agent uses `"Gen"` (`bible_parser.py:34`).
> This is a known inconsistency (see Known Issues).

### GeneratedHomily

```python
class GeneratedHomily:
    introduction: HomilySection
    reading_reflection: HomilySection
    practical_application: HomilySection
    conclusion: HomilySection
    occasion: Literal["mass", "marriage", "baptism", "funeral"]
    liturgical_date: str
```

---

## 8. Workflows (Runtime View)

### 8.1 Homily Preparation (Primary Flow)

```mermaid
sequenceDiagram
    actor User
    participant UI as Next.js Frontend
    participant WS as Chat Orchestrator
    participant LA as Liturgy Agent
    participant HA as Homily Agent

    User->>UI: "I need a homily for next Sunday"
    UI->>WS: WebSocket: message
    WS->>WS: calculate_date("next Sunday") → YYYY-MM-DD
    WS->>+LA: A2A SendMessage: get_readings(occasion="mass", date="YYYY-MM-DD")
    LA-->>-WS: liturgical day + readings
    WS->>UI: Show readings to user
    User->>UI: "Generate a homily"
    UI->>WS: WebSocket: message
    WS->>+HA: A2A SendMessage: generate(liturgical_data, preferences)
    HA-->>-WS: full homily (4 sections)
    WS->>UI: Show homily with refine options
```

### 8.2 Occasion-Specific Homily (Marriage, Baptism, Funeral)

```mermaid
sequenceDiagram
    actor User
    participant WS as Chat Orchestrator
    participant LA as Liturgy Agent
    participant HA as Homily Agent

    User->>WS: "I need a wedding homily for March 15th"
    WS->>WS: extract date + occasion=marriage
    WS->>+LA: A2A SendMessage: get_lectionary(occasion="marriage")
    LA-->>-WS: ritual lectionary options
    WS->>User: Show lectionary choices
    User->>WS: Select readings + preferences
    WS->>+HA: A2A SendMessage: generate(marriage context + readings)
    HA-->>-WS: marriage-specific homily
    WS->>User: Show homily
```

### 8.3 Date Validation

```
User: "Is February 30th valid?"
  → WS: get_current_date + calculate_date → "February 30th doesn't exist"
  → Immediate response (no A2A needed)
```

---

## 9. Configuration

All agents are configured via environment variables. See `.env.example` for a
complete template.

### LLM Provider Selection

Defined in `packages/prete-agent-support/src/prete_agent_support/llm.py`. The factory selects
the **first available API key** in priority order:

```
ANTHROPIC_API_KEY → GOOGLE_API_KEY → OPENAI_API_KEY
```

Only one provider is active per session.

| To use | Set | Leave empty |
|--------|-----|-------------|
| **Claude (Anthropic)** | `ANTHROPIC_API_KEY` | `GOOGLE_API_KEY`, `OPENAI_API_KEY` |
| **Gemini (Google)** | `GOOGLE_API_KEY` | `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` |
| **OpenAI / compatible** | `OPENAI_API_KEY` | `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY` |

OpenAI-compatible providers (Fireworks, Groq, Together, Ollama, vLLM) all use
`ChatOpenAI` with `OPENAI_BASE_URL`:

| Provider | `OPENAI_BASE_URL` | `OPENAI_MODEL_NAME` |
|----------|-------------------|---------------------|
| OpenAI | `https://api.openai.com/v1` | `gpt-4-turbo-preview` |
| Fireworks AI | `https://api.fireworks.ai/inference/v1` | `accounts/fireworks/models/llama-v3p1-70b-instruct` |
| Groq | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` |
| Ollama (local) | `http://localhost:11434/v1` | `llama3.2` |

### LLM Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `ANTHROPIC_API_KEY` | — | API key for Claude |
| `ANTHROPIC_MODEL_NAME` | `claude-3-5-sonnet-20241022` | Anthropic model name |
| `ANTHROPIC_BASE_URL` | `https://api.anthropic.com` | Anthropic endpoint (for proxies/emulators) |
| `GOOGLE_API_KEY` | — | API key for Gemini |
| `GOOGLE_MODEL_NAME` | `gemini-flash-lite-latest` | Google model name |
| `OPENAI_API_KEY` | — | API key for OpenAI and compatible providers |
| `OPENAI_MODEL_NAME` | `gpt-4-turbo-preview` | OpenAI/compatible model name |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | OpenAI/compatible endpoint |

### Shared (all services)

| Variable | Default | Description |
|----------|---------|-------------|
| `LOG_LEVEL` | `INFO` | Logging level (DEBUG, INFO, WARNING, ERROR) |
| `LOG_JSON_FORMAT` | `false` | Structured JSON logging |
| `A2A_BASIC_AUTH_USERNAME` | — | HTTP Basic Auth for A2A communication |
| `A2A_BASIC_AUTH_PASSWORD` | — | HTTP Basic Auth password |

### Chat Orchestrator

| Variable | Default | Description |
|----------|---------|-------------|
| `ORCHESTRATOR_API_KEY` | — | Bearer key for `/v1/*`. Must not be named `OPENAI_API_KEY`, which is the upstream provider key |
| `WS_JWT_SECRET` | — | JWT secret for WebSocket auth (transitional) |
| `CORS_ORIGINS` | `http://localhost:3003,http://localhost:3000` (Compose) | Allowed CORS origins (comma-separated); standalone FastAPI defaults to localhost:3000 |
| `A2A_LITURGY_URL` | `http://localhost:8001` | Liturgy agent HTTP URL |
| `A2A_HOMILY_URL` | `http://localhost:8002` | Homily agent HTTP URL |
| `RATE_LIMIT_MESSAGES_PER_HOUR` | `5` | Per-identity hourly message quota |
| `RATE_LIMIT_MESSAGES_PER_DAY` | `20` | Per-identity daily message quota |
| `CHAT_REQUEST_TIMEOUT_SECONDS` | `180` | Wall-clock bound for one `/v1` request (buffered, streamed, utility) |

### OpenWebUI

OpenWebUI is an alternative local client in the `dev` Compose profile, not the
production UI. Its host port is `3001`.

| Variable | Default | Description |
|----------|---------|-------------|
| `WEBUI_SECRET_KEY` | — | OpenWebUI session signing |
| `OPENAI_API_BASE_URL` | `http://chat-orchestrator:8000/v1` | Where OpenWebUI sends chat requests |
| `OPENAI_API_KEY` | `${ORCHESTRATOR_API_KEY}` | OpenWebUI's name for the bearer token it sends |
| `ENABLE_FORWARD_USER_INFO_HEADERS` | `True` | Sends `X-OpenWebUI-User-Id`, the per-user rate-limit key |

### LibreChat

LibreChat is a local development or rollback client on host port `3002`. With
the default production stack already running, start it with the `dev` profile
and target its service:
`docker compose --profile dev -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml -f deploy/librechat/docker-compose.librechat.yml up -d librechat`.
The public Caddy route remains on prete-chat. Deployment details and the pinned
version live in [`deploy/librechat/README.md`](deploy/librechat/README.md).

| Variable | Default | Description |
|----------|---------|-------------|
| `LIBRECHAT_IMAGE_TAG` | `v0.8.7` | Pinned LibreChat release (latest stable as of 2026-09-18) |
| `PRETE_API_BASE_URL` | `http://chat-orchestrator:8000/v1` | API root LibreChat targets |
| `LIBRECHAT_JWT_SECRET` | — | Session tokens (`openssl rand -hex 32`) |
| `LIBRECHAT_JWT_REFRESH_SECRET` | — | Refresh tokens (`openssl rand -hex 32`) |
| `LIBRECHAT_CREDS_KEY` | — | Credential encryption key (`openssl rand -hex 32`) |
| `LIBRECHAT_CREDS_IV` | — | Credential encryption IV (`openssl rand -hex 16`) |
| `LIBRECHAT_DOMAIN_CLIENT` / `LIBRECHAT_DOMAIN_SERVER` | `http://localhost:3002` | Public URL LibreChat advertises |
| `LIBRECHAT_ALLOW_REGISTRATION` | `true` | Open registration; disable once pilot accounts exist |

`deploy/librechat/librechat.yaml` forwards `X-User-ID`, `X-Conversation-ID`,
`X-Message-ID` and `X-User-Email`, and disables LibreChat Memory, RAG, web
search, Agents/MCP, and title generation so the shell does not duplicate or
invoke the agent runtime.

### Liturgy Agent

| Variable | Default | Description |
|----------|---------|-------------|
| `DATABASE_PATH` | `/app/data/liturgy_cache.db` | Cache database (Docker path) |
| `EVANGELIZO_BASE_URL` | `https://publication.evangelizo.ws` | Publication API base for daily Mass readings (fixture/CI override) |
| `CACHE_TTL_SECONDS` | `86400` | Cache freshness (24h) |
| `AGENT_URL` | localhost and agent port | Advertised root URL; must equal the configured client endpoint |

### Homily Agent

| Variable | Default | Description |
|----------|---------|-------------|
| `EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | Embedding model for RAG |
| `RAG_TOP_K` | `5` | Documents to retrieve per query |
| `RAG_MIN_SIMILARITY` | `0.7` | Minimum cosine similarity threshold |
| `HOMILY_MODEL_TIMEOUT_SECONDS` | `45` | Provider deadline per composition attempt; SDK retries disabled |
| `HOMILY_MAX_OUTPUT_TOKENS` | `4096` | Provider output cap, configurable within model limits |
| `HOMILY_REQUEST_TIMEOUT_SECONDS` | `110` | Client budget; server deadline is budget minus 5s |
| `AGENT_URL` | localhost and agent port | Advertised root URL; must equal the configured client endpoint |

---

## 10. Testing

> **Verification levels:** [`docs/verification-levels.md`](docs/verification-levels.md)
> records how each module was actually tested — unit, container, integration with a
> stubbed model, and end-to-end against a real model — and which level caught which
> class of defect. [`docs/testing.rst`](docs/testing.rst) describes an intended
> strategy and names tooling that is not installed; prefer the former.

### Test Locations

| Location | Path | Files | Layer |
|----------|------|:-----:|-------|
| Agent support | `packages/prete-agent-support/tests/` | 4 | Unit |
| Chat Core | `packages/chat-core/tests/` | Runtime and package boundary | Unit |
| Chat Orchestrator | `packages/chat-orchestrator/tests/` | HTTP/SSE/WebSocket | Unit |
| Liturgy Agent | `packages/liturgy-agent/tests/` | 4 | Unit |
| Homily Agent | `packages/homily-agent/tests/` | 1 | Unit |
| prete-chat (native UI) | `packages/prete-chat/tests/` | 8 | Unit |
| Contracts | `contracts/tests/` | 7 | Static + Live + E2E |


### Running Tests

```bash
# --- Package unit tests ---
cd packages/prete-agent-support && uv run pytest -v
cd packages/liturgy-agent && uv run python -m pytest -v
cd packages/homily-agent && uv run python -m pytest -v
(cd packages/chat-core && uv run pytest -v)
(cd packages/chat-orchestrator && uv run pytest -v)
cd packages/prete-chat && uv run pytest -v

# --- Contract tests (static definition, no agents needed) ---
cd contracts && uv run pytest tests/test_liturgy_contract.py::TestContractCompliance \
               tests/test_homily_contract.py::TestHomilyContractDefinition -v

# --- Deterministic live contracts: use the all-host fixture workflow in contracts/README.md ---
cd contracts && uv run pytest tests/ -v

# --- Compatibility: --no-docker is accepted and is a no-op ---
cd contracts && uv run pytest tests/ -v --no-docker

# --- With coverage ---
cd packages/liturgy-agent && uv run python -m pytest --cov=src/liturgy_agent tests/

# --- Specific module ---
cd packages/prete-agent-support && uv run pytest tests/test_sdk_messages.py -v
```

> **Note:** Contract live/E2E tests require explicitly started agents and a
> deterministic upstream fixture. Follow the all-host workflow in
> [`contracts/README.md`](contracts/README.md) for ports, credentials and cleanup.
> `contracts/tests/conftest.py` never manages the shared Compose stack.

### Test Categories

| Type | Scope | Location | Notes |
|------|-------|----------|-------|
| Unit | Individual modules, isolated | `packages/*/tests/` | Fast, no external dependencies, uses mocks |
| Contract definition | Static JSON contract validation | `contracts/tests/test_*_contract.py` | No agents needed; validates fields, domain operations, error codes |
| Live agent | A2A SendMessage against running agent | `contracts/tests/test_*_contract.py` | Required services/capabilities fail if unavailable; only real upstream checks are opt-in |
| E2E | Full user → chat → agent flows | `contracts/tests/test_*_e2e.py` | Requires an explicitly started test stack; fixtures never manage Compose |

### CI

Contract tests run on push/PR to `main` via
[`.github/workflows/contract-tests.yml`](.github/workflows/contract-tests.yml).
See [`contracts/README.md`](contracts/README.md) for full details.

---

## 11. Known Issues & Technical Risks

The following are significant issues identified during code review. Issues marked
**Resolved** have been fixed in the codebase but are listed here for historical
reference.

| ID | Severity | Issue | File | Status |
|----|----------|-------|------|--------|
| 1 | Critical | `backend/` path references → `packages/` — 17+ files pointed to non-existent directory | Multiple | **Partially Resolved** (2026-05-19): 4 Sphinx toctree entries remain (`:doc:\`backend/index\``) |
| 3 | Critical | A2A transport sent to `/a2a` but server listened on `/` — all HTTP A2A calls returned 404 | `transport.py:174` | **Resolved** (2026-05-19): URL changed to `/` |
| 4 | Critical | Blocking `graph.invoke()` inside async method blocked event loop | `homily-agent/main.py:124` | **Resolved** (2026-05-19): changed to `await graph.ainvoke()` |
| 5 | Critical | `_validate_node` called `validate_homily()` but discarded return value | `homily-agent/graph.py:117-122` | **Resolved** (2026-05-19): result now assigned and set on state |
| 6 | Important | Cache permanently disabled (`if False and cached`) | `liturgy-agent/cache.py` | **Resolved** (2026-05-19): guard removed, cache functional |
| 7 | Important | Vatican scraper fetched static URL regardless of date | `liturgy-agent/scrapers.py` | **Resolved** (2026-05-19): dead code removed |
| 9 | Important | Bible abbreviations inconsistent: liturgy uses `"Gn"`, homily uses `"Gen"` | `agent.py:259` vs `bible-parser.py:34` | Active |
| 10 | Cleanup | `langchain-fireworks` removed — Fireworks now uses `ChatOpenAI` | `llm.py` | **Resolved** (2026-05-26) |
| 11 | Important | `_format_node` does not persist successful `formatted_text` | `homily-agent/graph.py` | **Partially Resolved** (2026-10-08): errors propagate; successful formatted text remains unused |
| 12 | Important | `_chunk_text` never terminates if `overlap >= chunk_size` | `homily-agent/rag/retrieval.py:258` | Active |
| 13 | Important | Raw Pydantic conversion of liturgical dictionaries | `liturgy-agent/agent.py:agent_node` | **Resolved**: daily upstream shapes/completeness use controlled `ScraperError`, poisoned cache rows invalidate; unused legacy graph conversion removed |
| 14 | Minor | `datetime.utcnow()` deprecated in Python 3.12 | `liturgy-agent/cache.py` | **Resolved** (2026-10-08): cache uses `datetime.now(timezone.utc)` |
| 15 | Important | Noncanonical occasions in model-built homily requests | `chat-core/tools.py` | **Resolved** (2026-10-08): sunday/weekday/daily normalize to mass; explicit conflicting nested occasions are rejected |

### Technical Risks

| Risk | Impact | Mitigation |
|------|--------|------------|
| LLM provider API outage | Supervisor/Homily affected | Direct Liturgy retrieval remains available without a provider |
| ChromaDB corruption | RAG returns empty results | `reset_collection()` method available; periodic re-indexing |
| WebSocket connection leak | Orphaned connections consume resources | Heartbeat mechanism not yet implemented (see code review report) |
| Graph execution timeout | Slow or stuck invocation | Shared `application.run_chat` bounds HTTP/legacy WebSocket turns with `CHAT_REQUEST_TIMEOUT_SECONDS`; adapters return their existing timeout/error frames |

### Non-Architectural Issues

Issues affecting frontend, Docker, E2E, or infrastructure are tracked in the
[full code review report](docs/code-review-report.html). Key items:

| Area | Issue |
|------|-------|
| Frontend | No server-side password validation on registration |
| Frontend | No WebSocket heartbeat/ping mechanism |
| Frontend | `prose-liturgy` Tailwind class does nothing |

| E2E | Required A2A calls use matching Basic Auth helpers; deterministic authenticated contracts run in CI |
| E2E | Services start explicitly; bounded `wait_for_health.py` fails on readiness exhaustion; pytest never tears down Compose |

---

## 12. Architecture Decision Log

This log records significant architectural decisions, their rationale, and
trade-offs.

| ID | Date | Decision | Rationale | Trade-offs |
|----|------|----------|-----------|------------|
| ADR-001 | 2026-05-19 | A2A over MCP for inter-agent communication | MCP is tool-focused (model-to-tool); A2A is agent-to-agent with task lifecycle | A2A less mature ecosystem; no stdlib in Python |
| ADR-002 | 2026-05-19 | HTTP-only transport (remove stdio) | Microservices deployment; stdio added complexity for no benefit in containerized env | Loses ability to run agents as subprocesses for debugging |
| ADR-003 | 2026-05-19 | SQLite for agent caching | Single-instance agents; no distributed cache needed | Not suitable for multi-replica scaling |
| ADR-004 | 2026-05-19 | Evangelizo as sole scraper source | Vatican scraper was dead code (always returned same static page) | Single source of truth; no fallback if Evangelizo is down |
| ADR-005 | 2026-05-19 | ChromaDB as vector store (no Pinecone) | Zero cloud dependency; local-only deployment; Pinecone code never written | Not horizontally scalable; no managed backup |
| ADR-006 | 2026-05-19 | sentence-transformers for embeddings | Local execution, no API costs, deterministic | Limited to smaller models; no access to OpenAI-quality embeddings |
| ADR-007 | 2026-05-26 | Lazy init RAG in homily agent | ChromaDB + sentence-transformers are heavy (200ms+ startup) | First request is slower; error surfaces at runtime not at import |
| ADR-008 | 2026-09-18 | Multiple chat shells over one OpenAI-compatible boundary (LibreChat + OpenWebUI + transitional WebSocket) | Shells own generic chat-product concerns; Prête keeps the agent runtime; each shell is independently replaceable | Two UIs to operate; the boundary contract must stay client-neutral; shell-specific auxiliary requests (titles, tags) must be disabled client-side |
| ADR-009 | 2026-09-18 | Native UI: Chainlit 2.12.0 as a separate service (`packages/prete-chat`) importing the `chat_orchestrator.application` seam in-process, with its own PostgreSQL for users and conversation history | Keeps the OpenAI API as the interoperability boundary; the core never imports Chainlit and stays stateless; the native UI sees LangGraph tool events directly; a UI failure cannot take down `/v1`; dependency drift stays in the app's own lock | One more service and database to operate; the seam (`application.py`) is now the shared execution path and must stay behaviour-neutral for `/v1`; package boundary superseded by ADR-012 |
| ADR-010 | 2026-11-27 | [Make prete-chat the production chat](docs/adr/0010-prete-chat-production-ui.md) | Default Compose and Caddy route use Chainlit at the public chat hostname; legacy frontend, OpenWebUI, and LibreChat remain local development or rollback choices | Existing accounts and conversations are not migrated; each UI retains its own data store |
| ADR-011 | 2026-11-30 | [Official A2A 1.0 SDK](docs/adr/0011-official-a2a-sdk.md) | Remove duplicated protocol stack; keep domain logic and thin application policies | Coordinated wire cutover; production TLS and TCK gates |

---

## 13. Code Review Cross-Reference

The full code review report is at `docs/code-review-report.html` (39 issues,
May 2026). It covers:

- **14 frontend issues**: React, WebSocket, Next.js, auth, CSS
- **16 backend agent issues**: A2A Protocol, Liturgy, Homily, Chat Orchestrator
- **8 infrastructure issues**: Docker, CI/CD, docs, config
- **5 contract/data issues**: Schema mismatch, dead paths, validation

Issues #1–#14 in §11 of this document are a subset of the review findings,
filtered to **architectural and backend issues only**. The full report contains
the complete list with detailed reproduction steps and fix recommendations.

---

## 14. Native UI — prete-chat (Chainlit)

**Location**: `packages/prete-chat/` · **Port**: `127.0.0.1:3000` → container
8000 · **Public route**: `https://chat.prete-a-porter.dev` via Caddy · **Local
start**: `docker compose up -d --build` · **Production**: root Compose plus
`deploy/a2a-tls/docker-compose.a2a-tls.yml`.

The default production UI imports `chat_core.application` **in-process**.
It never calls `/v1/*` and needs no `ORCHESTRATOR_API_KEY`; the core never
imports Chainlit. Failures are isolated: a UI crash cannot take down the API.
The base Compose file uses HTTP between agents for local and CI use; production
requires the TLS overlay and operator-provisioned certificates.

| Module | Purpose |
|---|---|
| `presentation.py` | Transient progress, lazy timestamped answer, completion-only actions and interruption handling |
| `app.py` | Chainlit entry point: lifecycle hooks (start/resume/message/settings/stop/logout), starters, quota, one boundary log line per turn |
| `runner.py` | The streaming and quota seam (`application.stream_chat`, rate limiter) — the test seam |
| `history.py` | Model-visible history: in-session accumulation and `ThreadDict` reconstruction (user/assistant text only) |
| `auth.py` | Password auth (bcrypt off the event loop) and optional Google OAuth with verified email and stable subject binding |
| `data_layer.py` | `SerializedSQLAlchemyDataLayer`: the bundled layer with statements serialized |
| `preferences.py` / `actions.py` | Italian controls mapped to `ChatPreferences`; refinement actions composed into user turns |
| `errors.py` / `labels.py` | Italian status text; tool-step titles |
| `scripts/create_user.py` | Operator provisioning (no stock signup) |

**Persistence**: its own PostgreSQL (`prete-chat-db`, `postgres:17.6-alpine`;
schema `deploy/chainlit/init.sql`) holding new production users, threads, steps,
elements and feedbacks. Conversation history is canonical there; the core
stores nothing. Legacy SQLite data is preserved, and no account or conversation
migration runs. Deploy, upgrade and backup procedures live in
`deploy/chainlit/README.md`.

**Configuration**: `DATABASE_URL` (`postgresql+asyncpg://…` enables persistence
**and** login; anything else keeps POC mode), `CHAINLIT_AUTH_SECRET`,
`CHAINLIT_URL`, `PRETE_CHAT_DB_PASSWORD`, optional `OAUTH_GOOGLE_CLIENT_ID` /
`OAUTH_GOOGLE_CLIENT_SECRET`,
`RATE_LIMIT_DB_PATH` (its own SQLite), plus the shared LLM/A2A/timeout/quota
variables. Runtime values belong in the ignored `.env`. For production, set
`CHAINLIT_URL=https://chat.prete-a-porter.dev` and register
`https://chat.prete-a-porter.dev/auth/oauth/google/callback` with Google. Google
login requires both credentials and accepts accounts with verified Google email
addresses. Chainlit is pinned exactly.

Google login setup and linking semantics live in `deploy/chainlit/README.md`
(“Optional Google login”). Keep the same normalized email identifier for both
login paths; private password hashes stay server-side and the stored Google
subject survives password logins.

**Local development / rollback clients**: with the default stack running, start
OpenWebUI and the legacy frontend with `docker compose --profile dev -f docker-compose.yml -f deploy/a2a-tls/docker-compose.a2a-tls.yml up -d --build frontend openwebui`
(ports 3001 and 3003). Add LibreChat at port 3002 with the `dev` profile and
its overlay. These clients keep separate accounts and history; they do not
migrate data into Chainlit.

**Rules**: do not route OpenAI clients through Chainlit, and never import
Chainlit from the core — `application.py` is the shared execution path. Public
DNS and Google OAuth credentials are operator configuration. Retention and acceptance of the preference controls remain
owner decisions (plan §29).

---

## Document History

| Date | Change |
|------|--------|
| 2026-05-19 | Created — consolidated from SPECIFICATION.md, SPECIFICATION_PLAN.md, and package docs |
| 2026-05-26 | Rewritten for accuracy: corrected config defaults, resolved issue statuses, removed Pinecone/stdio references, added arc42-style sections (constraints, ADRs, quality goals), linked code review report |
| 2026-09-18 | Client boundary: LibreChat added as a second shell (`deploy/librechat/`) alongside OpenWebUI; `/v1` identity headers and timeout documented; ADR-008 added; stale checkpointer references removed |
| 2026-09-18 | Native UI: Chainlit service (`packages/prete-chat`) with its own PostgreSQL, password auth, Italian UX, preferences and refinement actions; `application` seam extracted in chat-orchestrator; ADR-009; known issue #15 added; `prete-chat` added to both CI matrices |
| 2026-12-04 | Extract shared `chat-core` Python runtime; both application adapters depend on it; no new service (ADR-012) |
| 2026-11-27 | prete-chat becomes the default production UI at `chat.prete-a-porter.dev`; other clients use the `dev` profile and A2A Inspector uses the separate `debug` profile; Google OAuth callback and allowlist operations documented; ADR-010 added |
