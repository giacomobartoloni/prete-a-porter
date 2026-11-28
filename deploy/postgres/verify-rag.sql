\set ON_ERROR_STOP on
BEGIN;
SET LOCAL ROLE rag_writer;
INSERT INTO rag.corpora VALUES ('fixture', repeat('a',64));
INSERT INTO rag.chunks VALUES ('fixture','one','testo sintetico','{}');
INSERT INTO rag.embedding_profiles VALUES
    (repeat('b',64),2,'{}'), (repeat('c',64),3,'{}');
INSERT INTO rag.releases(id,corpus_id,profile_id,dimensions) VALUES
    ('two','fixture',repeat('b',64),2), ('three','fixture',repeat('c',64),3);
INSERT INTO rag.embeddings VALUES
    ('two','fixture','one',2,'[1,0]'), ('three','fixture','one',3,'[1,0,0]');
RESET ROLE;
SET LOCAL ROLE rag_owner;
SELECT rag.publish_release('two',1);
SELECT rag.publish_release('three',1);
RESET ROLE;
SET LOCAL ROLE rag_reader;
DO $body$
BEGIN
    IF (SELECT release_id FROM rag.active_release) <> 'three' THEN
        RAISE EXCEPTION 'Unexpected active release';
    END IF;
    IF has_table_privilege(current_user,'rag.embeddings','INSERT') THEN
        RAISE EXCEPTION 'Reader can write';
    END IF;
END $body$;
RESET ROLE;
SET LOCAL ROLE rag_reader;
DO $body$
DECLARE
    distance double precision;
BEGIN
    WITH selected AS MATERIALIZED (
        SELECT embedding FROM rag.embeddings WHERE release_id = 'two'
    )
    SELECT embedding OPERATOR(extensions.<=>) '[1,0]'::extensions.vector
    INTO STRICT distance FROM selected;
    IF distance IS DISTINCT FROM 0.0 THEN
        RAISE EXCEPTION 'Unexpected cosine distance: %', distance;
    END IF;
END $body$;
RESET ROLE;
SET LOCAL ROLE rag_writer;
DO $body$
BEGIN
    IF has_table_privilege(current_user,'rag.releases','UPDATE')
       OR has_function_privilege(current_user,'rag.publish_release(text,bigint)','EXECUTE') THEN
        RAISE EXCEPTION 'Writer can publish';
    END IF;
    BEGIN
        INSERT INTO rag.chunks VALUES ('fixture','extra','test','{}');
        RAISE EXCEPTION 'Immutable corpus accepted insert' USING ERRCODE = 'XX000';
    EXCEPTION WHEN raise_exception THEN
        NULL;
    END;
END $body$;
ROLLBACK;
