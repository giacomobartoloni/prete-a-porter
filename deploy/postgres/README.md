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
