\set ON_ERROR_STOP on
DO $$
BEGIN
    IF has_schema_privilege('rag_reader', 'chainlit', 'USAGE')
       OR has_schema_privilege('rag_writer', 'chainlit', 'USAGE')
       OR has_schema_privilege('chainlit_app', 'rag', 'USAGE')
       OR has_schema_privilege('rag_reader', 'rag', 'CREATE')
       OR has_schema_privilege('rag_writer', 'rag', 'CREATE')
       OR has_schema_privilege('chainlit_app', 'chainlit', 'CREATE')
       OR has_schema_privilege('rag_reader', 'public', 'CREATE')
       OR has_table_privilege('rag_reader', 'chainlit.users', 'SELECT')
       OR has_table_privilege('rag_writer', 'chainlit.users', 'SELECT')
       OR NOT has_table_privilege('chainlit_app', 'chainlit.users', 'INSERT')
       OR pg_has_role('rag_writer', 'rag_owner', 'MEMBER')
       OR pg_has_role('chainlit_app', 'chainlit_owner', 'MEMBER')
    THEN
        RAISE EXCEPTION 'Unexpected application privileges';
    END IF;
END $$;
SET ROLE rag_reader;
SET search_path = rag, extensions, pg_catalog;
SELECT '[1,0]'::vector <=> '[1,0]'::vector AS cosine_distance;
RESET ROLE;
SET ROLE chainlit_app;
SET search_path = chainlit, pg_catalog;
SELECT count(*) FROM users;
RESET ROLE;
