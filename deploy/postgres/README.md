# Shared PostgreSQL foundation (experimental)

This overlay is an opt-in E3 development fixture. It does not replace the
existing Chainlit database or Chroma and must not mount their volumes.
No data migration is supported. Never use a production Compose project
for this rehearsal.

Set a strong SHARED_POSTGRES_ADMIN_PASSWORD in the local environment.
From the repository root:

```sh
docker compose -p prete-rag-eval -f docker-compose.yml -f deploy/postgres/docker-compose.postgres.yml up -d shared-postgres
docker compose -p prete-rag-eval -f docker-compose.yml -f deploy/postgres/docker-compose.postgres.yml exec shared-postgres psql -U postgres -d preteaporter -f /bootstrap/postgres/bootstrap.sql
```

Repeat bootstrap to check idempotence. The role logins have no password
until explicitly provisioned. Use interactive psql password commands
with distinct secrets, never put passwords in SQL files or shell history.
Do not pass the administrator credential to application containers.

The bootstrap creates Chainlit tables under chainlit and reserves rag for
the future versioned corpus schema. The vector extension lives under
extensions. The writer deliberately receives no blanket table privileges.
Future storage DDL must explicitly grant staging rights.

The tag pins pgvector's release and PostgreSQL major, not the image
digest. Resolve and verify the digest before production packaging.
The fixture is not a cutover: application routing, role-session tests,
schema version ledger and recovery rehearsal remain required.


## RAG schema and externally managed ingestion

After bootstrap, apply the fresh schema in the disposable fixture:

```sh
docker compose -p prete-rag-eval -f docker-compose.yml -f deploy/postgres/docker-compose.postgres.yml exec shared-postgres psql -U postgres -d preteaporter -f /bootstrap/postgres/rag-schema.sql
```

The corpus ingestion pipeline is owner-managed and outside this implementation.
Use PostgresWriter with the rag_writer role and the same complete profile JSON
used by LocalEncoder. Encode passages before staging. Publish only after
independent corpus and artifact validation, using the administrator or rag_owner
and rag.publish_release(release_id, expected_count). No automatic publication.

For an experimental homily-agent runtime, configure RAG_BACKEND=postgres,
RAG_DATABASE_URL (reader role only), RAG_PROFILE_PATH and RAG_MODEL_DIR.
The model directory must be read-only and contain exactly the hashed artifacts
declared in the profile. RAG_HYBRID=true opts into Italian FTS plus RRF.
RAG_TOP_K defaults to 5; PostgreSQL RAG_MIN_SIMILARITY defaults to -1.
Do not reuse the old Chroma threshold without calibration.

The runtime currently requires psycopg, psycopg-pool, transformers and
onnxruntime; the frozen production dependency lock must be resolved and
verified before enabling this configuration in the deployed image.
Chroma remains the default. No existing data transfer is supported.
