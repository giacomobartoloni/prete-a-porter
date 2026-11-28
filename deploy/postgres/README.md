# Shared PostgreSQL foundation

Experimental fresh-install overlay for PostgreSQL 17 and pgvector. It does not replace the current Chainlit or Chroma services yet. No data migration is supported.

From the repository root, supply distinct strong passwords through the environment and run:

```sh
docker compose -f docker-compose.yml -f deploy/postgres/docker-compose.postgres.yml up -d shared-postgres
```

The new named volume is independent of existing data. The bootstrap creates two application schemas and an extension schema, with separate non-superuser application roles. Chainlit tables are initialized using the existing DDL under its schema owner. RAG table privileges are intentionally deferred to the storage PR. No host port is published.

This is a first-boot bootstrap, not an upgrade mechanism. Do not attach an existing database volume. Do not delete existing volumes. Image digest, live role isolation, readiness and application integration must be verified before adoption. The existing deployment remains the default.
