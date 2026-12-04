#!/bin/bash
# Fresh-volume initialization only. Never import or modify legacy volumes.
set -euo pipefail
: "${CHAINLIT_DB_PASSWORD:?required}"
: "${RAG_READER_PASSWORD:?required}"
: "${RAG_WRITER_PASSWORD:?required}"
psql -X --set=ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv chainlit_password CHAINLIT_DB_PASSWORD
\getenv reader_password RAG_READER_PASSWORD
\getenv writer_password RAG_WRITER_PASSWORD
BEGIN;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE ROLE chainlit_owner NOLOGIN;
CREATE ROLE rag_owner NOLOGIN;
CREATE ROLE chainlit_app LOGIN PASSWORD :'chainlit_password';
CREATE ROLE rag_reader LOGIN PASSWORD :'reader_password';
CREATE ROLE rag_writer LOGIN PASSWORD :'writer_password';
CREATE SCHEMA chainlit AUTHORIZATION chainlit_owner;
CREATE SCHEMA rag AUTHORIZATION rag_owner;
CREATE SCHEMA extensions;
CREATE EXTENSION vector WITH SCHEMA extensions;
REVOKE ALL ON SCHEMA chainlit, rag, extensions FROM PUBLIC;
GRANT USAGE ON SCHEMA chainlit TO chainlit_app;
GRANT USAGE ON SCHEMA rag, extensions TO rag_reader, rag_writer, rag_owner;
ALTER ROLE chainlit_app SET search_path = chainlit, pg_catalog;
ALTER ROLE rag_reader SET search_path = rag, extensions, pg_catalog;
ALTER ROLE rag_writer SET search_path = rag, extensions, pg_catalog;
ALTER DEFAULT PRIVILEGES FOR ROLE chainlit_owner IN SCHEMA chainlit
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO chainlit_app;
SET LOCAL ROLE chainlit_owner;
SET LOCAL search_path = chainlit, pg_catalog;
\i /opt/prete/chainlit.sql
RESET ROLE;
COMMIT;
SQL
