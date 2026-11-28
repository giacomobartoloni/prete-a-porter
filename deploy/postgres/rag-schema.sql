\set ON_ERROR_STOP on
BEGIN;
SELECT pg_advisory_xact_lock(81724001);
SET LOCAL ROLE rag_owner;
SET LOCAL search_path = rag, extensions, pg_catalog;
CREATE TABLE IF NOT EXISTS corpora (
    id text PRIMARY KEY,
    manifest_sha256 text NOT NULL CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$')
);
CREATE TABLE IF NOT EXISTS chunks (
    corpus_id text REFERENCES corpora(id),
    chunk_id text NOT NULL,
    content text NOT NULL CHECK (length(trim(content)) > 0),
    metadata jsonb NOT NULL CHECK (jsonb_typeof(metadata) = 'object'),
    PRIMARY KEY (corpus_id, chunk_id)
);
CREATE TABLE IF NOT EXISTS embedding_profiles (
    fingerprint text PRIMARY KEY CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    dimensions integer NOT NULL CHECK (dimensions BETWEEN 1 AND 16000),
    config jsonb NOT NULL,
    UNIQUE (fingerprint, dimensions)
);
CREATE TABLE IF NOT EXISTS releases (
    id text PRIMARY KEY,
    corpus_id text NOT NULL REFERENCES corpora(id),
    profile_id text NOT NULL,
    dimensions integer NOT NULL,
    validated boolean NOT NULL DEFAULT false,
    FOREIGN KEY (profile_id, dimensions) REFERENCES embedding_profiles(fingerprint, dimensions),
    UNIQUE (id, corpus_id, dimensions),
    UNIQUE (id, validated)
);
CREATE TABLE IF NOT EXISTS embeddings (
    release_id text NOT NULL,
    corpus_id text NOT NULL,
    chunk_id text NOT NULL,
    dimensions integer NOT NULL,
    embedding vector NOT NULL,
    CHECK (vector_dims(embedding) = dimensions AND vector_norm(embedding) > 0),
    PRIMARY KEY (release_id, chunk_id),
    FOREIGN KEY (release_id, corpus_id, dimensions) REFERENCES releases(id, corpus_id, dimensions),
    FOREIGN KEY (corpus_id, chunk_id) REFERENCES chunks(corpus_id, chunk_id)
);
CREATE TABLE IF NOT EXISTS active_release (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    release_id text NOT NULL,
    validated boolean NOT NULL DEFAULT true CHECK (validated),
    FOREIGN KEY (release_id, validated) REFERENCES releases(id, validated)
);
-- Writer may append fresh data only. All writes serialize with publication.
CREATE OR REPLACE FUNCTION guard_stage_insert() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, rag AS $body$
BEGIN
    PERFORM pg_advisory_xact_lock(81724001);
    IF TG_TABLE_NAME = 'chunks' THEN
        IF EXISTS (SELECT 1 FROM releases WHERE corpus_id = NEW.corpus_id AND validated) THEN
            RAISE EXCEPTION 'Published corpus is immutable';
        END IF;
    ELSIF TG_TABLE_NAME = 'embeddings' THEN
        IF EXISTS (SELECT 1 FROM releases WHERE id = NEW.release_id AND validated) THEN
            RAISE EXCEPTION 'Published release is immutable';
        END IF;
    ELSIF TG_TABLE_NAME = 'releases' THEN
        IF NEW.validated THEN
            RAISE EXCEPTION 'New release must be staged';
        END IF;
    END IF;
    RETURN NEW;
END $body$;
DROP TRIGGER IF EXISTS guard_stage ON chunks;
CREATE TRIGGER guard_stage BEFORE INSERT ON chunks FOR EACH ROW EXECUTE FUNCTION guard_stage_insert();
DROP TRIGGER IF EXISTS guard_stage ON embeddings;
CREATE TRIGGER guard_stage BEFORE INSERT ON embeddings FOR EACH ROW EXECUTE FUNCTION guard_stage_insert();
DROP TRIGGER IF EXISTS guard_stage ON releases;
CREATE TRIGGER guard_stage BEFORE INSERT ON releases FOR EACH ROW EXECUTE FUNCTION guard_stage_insert();

CREATE OR REPLACE FUNCTION publish_release(target text, expected_count bigint) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, rag AS $body$
DECLARE
    corpus text;
BEGIN
    PERFORM pg_advisory_xact_lock(81724001);
    SELECT corpus_id INTO STRICT corpus FROM releases WHERE id = target;
    IF expected_count IS NULL OR expected_count <= 0
       OR (SELECT count(*) FROM chunks WHERE corpus_id = corpus) <> expected_count
       OR (SELECT count(*) FROM embeddings WHERE release_id = target) <> expected_count THEN
        RAISE EXCEPTION 'Incomplete release';
    END IF;
    UPDATE releases SET validated = true WHERE id = target;
    INSERT INTO active_release(singleton, release_id) VALUES (true, target)
    ON CONFLICT (singleton) DO UPDATE SET release_id = EXCLUDED.release_id;
END $body$;
REVOKE ALL ON FUNCTION publish_release(text, bigint) FROM PUBLIC;
GRANT SELECT, INSERT ON corpora, chunks, embedding_profiles, releases, embeddings TO rag_writer;
-- Publication is restricted to the owner/admin; writer cannot update or delete.

GRANT SELECT ON corpora, chunks, embedding_profiles, releases, embeddings, active_release TO rag_reader;
COMMIT;
