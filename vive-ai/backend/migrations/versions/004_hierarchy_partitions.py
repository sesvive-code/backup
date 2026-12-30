from alembic import op

revision = "004_hierarchy_partitions"
down_revision = "003_source_access"


def upgrade():
    op.execute("ALTER TABLE rag.raptor_nodes ADD COLUMN partition_key text NOT NULL DEFAULT ''")
    op.execute("""CREATE INDEX ON rag.raptor_nodes(file_id,digest,model,chat_model,partition_key)""")
    op.execute("CREATE INDEX ON ingestion.source_file_versions(digest,file_id)")


def downgrade():
    raise RuntimeError("Changing hierarchy partition definitions requires a maintenance procedure")
