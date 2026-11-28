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
-- Runtime is read-only. Publication and staging permissions are intentionally
-- withheld until the validated-release immutability mechanism is implemented.
GRANT SELECT ON corpora, chunks, embedding_profiles, releases, embeddings, active_release TO rag_reader;
COMMIT;
