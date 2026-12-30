from alembic import op

revision = "001_workspace"
down_revision = None


def upgrade():
    for schema in ("ingestion", "knowledge", "rating", "rag", "agent", "migration", "audit"):
        op.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    op.execute("""
    CREATE TABLE ingestion.source_files (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      scope text NOT NULL, path text NOT NULL, digest text, active boolean NOT NULL DEFAULT true,
      error text, updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE(scope,path)
    );
    CREATE TABLE ingestion.source_file_versions (
      file_id bigint REFERENCES ingestion.source_files(id), digest text NOT NULL,
      indexed_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(file_id,digest)
    );
    CREATE TABLE ingestion.jobs (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, kind text NOT NULL, status text NOT NULL DEFAULT 'queued',
      owner text NOT NULL, input jsonb NOT NULL DEFAULT '{}', result jsonb, error text,
      done int NOT NULL DEFAULT 0, total int, cancel boolean NOT NULL DEFAULT false,
      created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ON ingestion.jobs(status,id);
    CREATE TABLE ingestion.job_items (
      job_id bigint REFERENCES ingestion.jobs(id), scope text NOT NULL, path text NOT NULL,
      status text NOT NULL, error text, PRIMARY KEY(job_id,scope,path)
    );
    CREATE TABLE ingestion.index_status (
      name text PRIMARY KEY, state text NOT NULL, detail text, updated_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE TABLE knowledge.entities (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      file_id bigint NOT NULL, digest text NOT NULL, kind text NOT NULL, ref text NOT NULL,
      code text NOT NULL, name text NOT NULL, parent_ref text, ordinal int NOT NULL,
      location jsonb NOT NULL, data jsonb NOT NULL,
      FOREIGN KEY(file_id,digest) REFERENCES ingestion.source_file_versions(file_id,digest),
      UNIQUE(file_id,digest,kind,ref)
    );
    CREATE INDEX ON knowledge.entities(file_id,digest,kind,parent_ref,ordinal);
    CREATE INDEX ON knowledge.entities(kind,lower(code));
    CREATE TABLE knowledge.chunks (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      entity_id bigint NOT NULL REFERENCES knowledge.entities(id) ON DELETE CASCADE,
      content text NOT NULL, location jsonb NOT NULL, fingerprint text NOT NULL,
      search tsvector GENERATED ALWAYS AS (to_tsvector('simple',content)) STORED
    );
    CREATE INDEX ON knowledge.chunks USING gin(search);
    CREATE INDEX ON knowledge.chunks(entity_id);
    CREATE TABLE knowledge.references (
      source_id bigint REFERENCES knowledge.entities(id) ON DELETE CASCADE,
      target_kind text NOT NULL, target_ref text NOT NULL, relation text NOT NULL,
      certainty text NOT NULL, PRIMARY KEY(source_id,target_kind,target_ref,relation)
    );
    CREATE VIEW knowledge.current_entities AS
      SELECT e.*,f.scope,f.path FROM knowledge.entities e JOIN ingestion.source_files f ON f.id=e.file_id
      WHERE f.active AND f.error IS NULL AND f.digest=e.digest;
    CREATE VIEW rating.ratebooks AS SELECT * FROM knowledge.current_entities WHERE kind='ratebook';
    CREATE VIEW rating.rate_tables AS SELECT * FROM knowledge.current_entities WHERE kind='table';
    CREATE VIEW rating.rate_table_rows AS SELECT * FROM knowledge.current_entities WHERE kind='row';
    CREATE VIEW rating.rate_routines AS SELECT * FROM knowledge.current_entities WHERE kind='routine';
    CREATE TABLE rag.raptor_nodes (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, file_id bigint NOT NULL,
      digest text NOT NULL, level int NOT NULL, summary text NOT NULL, children bigint[] NOT NULL,
      leaves bigint[] NOT NULL, embedding real[] NOT NULL, model text NOT NULL, chat_model text NOT NULL,
      FOREIGN KEY(file_id,digest) REFERENCES ingestion.source_file_versions(file_id,digest)
    );
    CREATE INDEX ON rag.raptor_nodes(file_id,digest,model,chat_model);
    CREATE TABLE rag.evaluation_results (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, owner text NOT NULL,
      result jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE TABLE migration.plans (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, entity_id bigint NOT NULL REFERENCES knowledge.entities(id),
      owner text NOT NULL, approver text, status text NOT NULL DEFAULT 'planned',
      snapshot jsonb NOT NULL, fingerprint text NOT NULL, result jsonb, created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE TABLE audit.events (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, actor text NOT NULL, action text NOT NULL,
      subject text NOT NULL, at timestamptz NOT NULL DEFAULT now()
    );
    """)


def downgrade():
    raise RuntimeError("Destructive downgrade requires an explicit database maintenance procedure")
