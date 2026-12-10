\set ON_ERROR_STOP on
BEGIN;
SELECT pg_advisory_xact_lock(81724001);
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE CONNECT, TEMPORARY ON DATABASE preteaporter FROM PUBLIC;
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'chainlit_owner') THEN
        CREATE ROLE chainlit_owner NOLOGIN;
        CREATE ROLE rag_owner NOLOGIN;
        CREATE ROLE chainlit_app LOGIN;
        CREATE ROLE rag_reader LOGIN;
        CREATE ROLE rag_writer LOGIN;
    END IF;
END $$;
CREATE SCHEMA IF NOT EXISTS chainlit AUTHORIZATION chainlit_owner;
CREATE SCHEMA IF NOT EXISTS rag AUTHORIZATION rag_owner;
CREATE SCHEMA IF NOT EXISTS extensions;
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA extensions;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace
        WHERE e.extname = 'vector' AND n.nspname = 'extensions'
    ) THEN
        RAISE EXCEPTION 'vector extension must reside in extensions';
    END IF;
END $$;
REVOKE ALL ON SCHEMA chainlit, rag, extensions FROM PUBLIC;
GRANT CONNECT ON DATABASE preteaporter TO chainlit_app, rag_reader, rag_writer;
GRANT USAGE ON SCHEMA chainlit TO chainlit_app;
GRANT USAGE ON SCHEMA rag, extensions TO rag_reader, rag_writer, rag_owner;
ALTER ROLE chainlit_app IN DATABASE preteaporter SET search_path = chainlit, pg_catalog;
ALTER ROLE rag_reader IN DATABASE preteaporter SET search_path = rag, extensions, pg_catalog;
ALTER ROLE rag_writer IN DATABASE preteaporter SET search_path = rag, extensions, pg_catalog;
ALTER DEFAULT PRIVILEGES FOR ROLE chainlit_owner IN SCHEMA chainlit
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO chainlit_app;
ALTER DEFAULT PRIVILEGES FOR ROLE rag_owner IN SCHEMA rag
    GRANT SELECT ON TABLES TO rag_reader;
-- Writer access is explicitly granted by future staging-table DDL, not globally.
SET LOCAL ROLE chainlit_owner;
SET LOCAL search_path = chainlit, pg_catalog;
\ir ../chainlit/init.sql
RESET ROLE;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA chainlit TO chainlit_app;
COMMIT;
