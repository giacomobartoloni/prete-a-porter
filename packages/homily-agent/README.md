# homily-agent

Homily generation agent. Communicates via the official **A2A 1.0 Python SDK**.

## Generation and refinement

The homily service owns Italian prose generation. It uses the shared provider
factory and composes four sections from full supplied readings, user preferences
and bounded retrieved passages. Refinement sends the complete existing draft and
new instructions to the model for a substantive rewrite.

`preferences.target_word_count` (50–3000) overrides the legacy length choice.
Without it, short/medium/long target 650/1100/1600 words. The ±15% range is
a preferred correction target, not a hard acceptance constraint. An explicit
`max_word_count` is a hard cap on the four section bodies; headings do not count. `preferences.instructions`
(up to 4000 characters) carries the full request, celebration and example.
Invalid JSON, blank sections or wrong length receive one corrective attempt.
For a valid draft with the wrong length, the second call is a focused editor:
it receives that draft and user constraints, without duplicating the original
long draft or retrieval context. Short drafts additionally retain the readings
for factual expansion.
After the second attempt, structurally valid prose that is still too long may
be shortened by removing the minimum necessary complete sentences from the
introduction and reading reflection. This edit is limited to drafts no more than 40% above the upper word limit.
The practical example, conclusion, first
sentences, quoted passages and ambiguous abbreviation boundaries are protected.
No words are invented and no sentence is cut midstream. Short or malformed output
is never repaired this way. Sentence removal is an editorial fallback and does not
guarantee semantic coherence; inspect real output when qualifying a model.
If both attempts miss the preferred range, return the closest complete draft that
respects the explicit cap (including an eligible first draft). An out-of-range
success includes optional `data.length_warning` with actual and effective target
word counts; the supervisor discloses the deviation without rewriting the prose.
No eligible draft yields the structured domain error `invalid_model_output`.
Provider truncation retains `output_token_limit`; provider exceptions are not
retried. No template is substituted. A valid structure/count is not a theological
or factual evaluation.

Retrieved context is limited to 12000 serialized JSON characters (including source labels), at most 2500 per
passage. Only model-selected source IDs that correspond to supplied passages are
reported. This records declared context use, not independently verified citation
entailment. When no usable corpus is available, the model uses the supplied
scripture and reports no theological sources.

Runtime limits are explicit and provider-specific tuning is supported:

| Variable | Default | Meaning |
|---|---|---|
| `HOMILY_MODEL_TIMEOUT_SECONDS` | `45` | Per composition attempt; SDK retries disabled |
| `HOMILY_MAX_OUTPUT_TOKENS` | `4096` | Provider output cap; set within your model's supported ceiling |
| `HOMILY_OPENAI_REASONING_EFFORT` | unset | Optional reasoning control for a supporting OpenAI-compatible model; never sent to other providers |
| `HOMILY_OPENAI_JSON_MODE` | `false` | Opt-in `response_format=json_object` for a supporting OpenAI-compatible provider |
| `HOMILY_REQUEST_TIMEOUT_SECONDS` | `110` | Client budget; server deadline is five seconds less; include retrieval overhead |

The homily transport makes one HTTP attempt, so a timed-out expensive generation
is not duplicated automatically. Keep the outer `CHAT_REQUEST_TIMEOUT_SECONDS`
large enough for the homily call plus orchestration (default 180 seconds).
The model call uses the native async adapter. Server-owned deadlines cancel the
operation; a local synchronous retrieval worker retains its admission slot until
it exits. At most four admitted requests per process; excess requests return
agent_busy without queueing. Local transport cancellation does not guarantee
remote computation or billing cancellation. A long requested text may exceed a
model's output limit: increase the cap only for a supporting model, or request a
shorter text; truncated/invalid prose is rejected. No setting guarantees a latency
or model-quality target without measuring the selected provider.

Provider packages for OpenAI-compatible, Anthropic and Google models are installed
through the shared prete-agent-support extras. `TEST_MODE=true` uses deterministic fixture prose
and disables real retrieval/model calls. It tests plumbing, not content quality.

## Corpus lifecycle and provenance

Ingestion upserts stable document IDs, so rerunning unchanged input does not add
duplicates and existing IDs receive corrected text. The generic `.txt` loader
uses relative paths rather than basenames, preserving distinct nested sources.
Collections created by the old generic loader require an explicit operator-run
reset/reindex to remove legacy IDs; no automatic migration deletes existing data.
Likewise, upserting a shorter source does not remove obsolete trailing chunks:
use a full reset/reindex when the source set or chunk layout changes.

`--reset` now clears an existing collection even in a fresh CLI process.
Retrieval excludes results without finite distance evidence. Chroma still uses
the local ONNX MiniLM embedding function; `EMBEDDING_MODEL` on the separate
sentence-transformers helper does not change this runtime path. Model changes
require a compatible embedding profile, a separate reindex and quality evaluation.

## Endpoints and skills

`POST /` exposes the official SDK JSON-RPC binding with `A2A-Version: 1.0`.
Use `SendMessage` with a `ROLE_USER` message and one native JSON object in
`parts[].data`. The operation is `generate`, `refine` or `adjust_tone`.
Successful replies are direct `ROLE_AGENT` messages with structured
`status: success`, `data.homily` and `data.sources`. Expected domain failures
return `status: error`; protocol failures are separate. The Agent Card is at
`GET /.well-known/agent-card.json`; `GET /health` is public.

Require explicit ISO liturgical date, consistent metadata, complete first
reading, psalm and Gospel, and a second reading for Sunday Mass. Revision and
tone adjustment require a nonblank full existing draft. See the [independent
application contracts](../../contracts/README.md) for examples and the real
SDK smoke tests; fixture data exercises all three operations without paid calls.

## Quick Start

Configure the complete Basic Auth pair first. For local fixture execution:

```bash
uv sync --locked
TEST_MODE=true uv run --locked python -m homily_agent.main --port 8002
```

```bash
curl -fsS http://localhost:8002/health
curl -fsS -u "$A2A_BASIC_AUTH_USERNAME:$A2A_BASIC_AUTH_PASSWORD" \
  http://localhost:8002/.well-known/agent-card.json
```

Production requires verified HTTPS. The generator and compiled graph now use
`await generator.generate(...)` and `await graph.ainvoke(...)`; the synchronous
`run_homily_generation` convenience is only for callers outside an event loop.

## Docker

```bash
docker compose up homily-agent
```

Build rapido (~1s) — le dipendenze pesanti per RAG/embeddings sono opzionali.

## Dependencies

Per l'uso base (senza RAG) basta installare il core:

```bash
uv sync
```

Per abilitare RAG/embeddings chromaDB + torch, usa l'extra `ml`:

```bash
uv sync --extras ml
```

> **Nota:** `torch`, `sentence-transformers` e `chromadb` sono in `[project.optional-dependencies] ml` per mantenere il build rapido. L'agente funziona senza, con graceful fallback.

## Structure

- `src/homily_agent/main.py` — Entry point + A2A handler
- `src/homily_agent/agent.py` — LangGraph agent
- `src/homily_agent/generator.py` — Homily generation logic
- `src/homily_agent/rag/` — RAG retrieval + theological corpus (opzionale)

## Corpus Ingestion

Popola ChromaDB con Bibbia CEI 2008 e Catechismo della Chiesa Cattolica per il RAG:

```bash
# Prerequisiti: dipendenze ML
uv sync --extras ml

# Ingest completo (default: support/bibbia2008/bcei2008/ + support/catechismo/...pdf)
uv run python scripts/ingest_corpus.py

# Reset e re-ingest
uv run python scripts/ingest_corpus.py --reset

# Path personalizzati
uv run python scripts/ingest_corpus.py --bible-dir /percorso/bibbia --ccc-path /percorso/ccc.pdf
```

Il corpus viene salvato in `data/chroma_db/` (persist directory di ChromaDB).

Da Docker (senza installare torch/bs4 sull'host), tramite il servizio one-off
`rag-ingest` di `docker-compose.yml`:

```bash
docker compose build homily-agent
docker compose run --rm rag-ingest --reset     # aggiungi --help per le opzioni
```

I parser (bs4/lxml/pymupdf) vengono installati nel container al volo; gli
embedding usano la stessa funzione ONNX MiniLM del retrieval a runtime.
`support/` è montato read-only, `data/chroma_db/` è condiviso con `homily-agent`.


Reasoning controls are an explicit provider/model profile choice, not the
default for every deployment; unsupported models may reject the option.
Confirm provider support before enabling it and qualify the complete workflow,
rather than selecting a mode solely from a single fast response.
See [Fireworks reasoning controls](https://docs.fireworks.ai/api-reference/post-chatcompletions).


The local Fireworks profile also enables JSON object mode, documented in
[Fireworks structured responses](https://docs.fireworks.ai/structured-responses/structured-response-formatting).
This constrains syntax; section/count validation still runs, and an output-token
limit can still truncate JSON. Other compatible providers must explicitly opt
in after support is checked. No such parameter is sent to Anthropic or Google.


For the tested DeepSeek V4.1 Flash profile, reasoning `none` was fast but failed
length adherence repeatedly. The final local qualification uses `low`, cap8192,
and JSON object mode: two complete browser workflows measured499→220 and503→209
body words after reload. This profile takes longer and one isolated generation
still exhausted8192 tokens. Treat these as scenario measurements; select supported
budgets and verify complete workflows for another deployment or model.


### Metadata-based retrieval and reference resolution

The storage-level `RetrievalService.lookup(filters, limit=...)` accepts
immutable, backend-neutral `MetadataFilter(field, operator, value)`
predicates. It supports AND-only scalar equality and numeric inclusive bounds
(`eq`, `lte`, `gte`). One to 16 predicates and an explicit limit of 1 to 100
are required. The Chroma adapter translates predicates to native metadata
filters; it reads an existing collection without initializing an encoder.
Exact results have stable chunk IDs, no cosine score, and deterministic ID
order. If the matching set exceeds the limit, lookup raises
`LookupLimitExceeded` rather than returning an arbitrary partial set.
No document type, reference syntax or domain coverage logic is built into
this API. It is an internal primitive, not an unrestricted public query tool.

`rag/references.py` is the domain adapter: it validates structured logical references,
builds the metadata predicates, validates returned locators, checks nominal
coverage and formats source labels. It bounds Bible matches to 32 records and
CCC matches to five. An over-limit result is an unavailable lookup, not an
absent source. A future backend must preserve these semantics and scope
queries to the active corpus/release; this PR does not implement a new store.


### Structured source selection

The optional top-level `references` request field is a bounded list of
logical source selectors, independent of authoring preferences:

```json
[
  {"source": "Bible", "locator": {"book": "Lc", "chapter": 15, "verse_start": 11, "verse_end": 32}},
  {"source": "CCC", "locator": {"paragraph": 2629}}
]
```

The shared `SourceReference` envelope contains a source identifier and scalar
coordinates; it has no theological types or database operators. The specialist
validates supported source IDs and exact coordinate shapes and translates them
to the existing metadata lookup. A single verse uses equal start/end values.
Book codes are those of the active corpus (Gen for Genesis, Gn for Jonah).
Unsupported sources, unknown fields, invalid intervals and noninteger numeric
coordinates are rejected before retrieval. Up to eight selectors are accepted;
duplicates are resolved once in input order.

The supervisor normalizes natural language into this typed tool argument
during its existing tool-selection call. Prose instructions, themes, parables
and old drafts are no longer scanned for exact locators. Those authoring
preferences still inform composition and semantic retrieval. Existing callers
that omit references retain semantic retrieval; no regex fallback is kept.

In the caller-owned draft context, omitted/null selection during refinement
retains a known selection, an explicit list replaces it, and an empty list
clears it. A new generation never inherits the preceding draft's selection.
Direct A2A calls are stateless and must send the desired list. No new checkpoint,
database or model call is introduced. Exact lookup selection is not a whitelist
for semantic retrieval and is distinct from model-declared used sources.
The model must still respect removals/replacements in the final text.

Legacy chunk metadata establishes nominal span coverage, not individual verse
boundaries. Canonical labels describe the actual stored ranges. Complete
canonical bodies that fit the existing context budget are supplied first;
oversized canonical bodies are skipped rather than mislabeled after
truncation. Existing generic text retains bounded excerpts. A lookup or
semantic failure does not invalidate evidence obtained by the other path.
The public sources list remains model-declared attribution to supplied
evidence, not a guarantee of theological correctness.

#### Lookup semantics and verification

Positive predicates exclude missing metadata fields. Integers and floats
compare numerically; boolean and string values remain distinct. The real
Chroma fixtures exercise these semantics; a future PostgreSQL adapter must
pass the same cases against the active release, rather than merely share the
Python signature. The record limit is not a byte, scan-cost or timeout
guarantee, and the internal lookup is not an authorization boundary.

The selected locators are model/caller-provided data, not authenticated user
intent. Successful lookup establishes a stored metadata match, not that the
model chose the intended source or used it correctly. Live provider generation,
refinement, replacement, removal and resume remain required qualification gates.


### Grounding diagnostics

The structured `rag_retrieval`, `rag_context`, and `rag_attribution`
messages distinguish raw/accepted vector candidates, exact lookup outcomes,
nominal coverage actually supplied after packing, budget skips, and the final
model-declared IDs. `requested_references` counts recognized locator candidates,
not authenticated affirmative user requests. No query preview, source body, draft, or arbitrary model ID
is emitted. A length correction receives the same bounded evidence as the
original attempt; unknown IDs are not copied from the old draft. Returned
labels remain structurally validated against the supplied sources, not a
claim that a theological assertion is entailed or pastorally correct.

Metadata lookup result-limit overflow is recorded separately from absent
references and backend unavailability; it never counts as a missing source.
The generic lookup contains no canonical coverage policy. That policy lives
in the resolver and is reused when measuring the supplied context.

The final editorial sentence-fitting step may remove sentences after the
model has declared its source IDs. Because the current output schema does not
map claims to individual sources, successful deterministic compression
withholds all of that attempt's declared source IDs and records only their
count. An unchanged draft retains structurally valid declarations. This
conservative policy can omit sources that remain relevant; it does not
establish entailment or mean that retrieval returned no evidence. No extra
model call or per-sentence attribution schema is introduced.
