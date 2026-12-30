-- Run as the schema owner/DBA with psql variables:
--   -v rag_schema=rag_rating_v1 -v app_role=rag_app -v worker_role=rag_worker
-- Create login roles/passwords through your secret-management process first.
-- Run migration as a separate owner role before applying these grants.
GRANT USAGE ON SCHEMA :"rag_schema" TO :"app_role", :"worker_role";
GRANT SELECT ON :"rag_schema".chunks, :"rag_schema".files, :"rag_schema".state TO :"app_role";
GRANT SELECT, INSERT ON :"rag_schema".embeddings TO :"app_role";
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA :"rag_schema" TO :"worker_role";
-- Runtime credentials cannot alter source evidence, delete files or run migrations.
-- Query embedding cache INSERT is intentionally allowed for the runtime role.
