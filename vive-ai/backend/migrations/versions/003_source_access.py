from alembic import op

revision = "003_source_access"
down_revision = "002_rating_catalog"


def upgrade():
    op.execute("""
        CREATE VIEW ingestion.authorized_files AS
        SELECT * FROM ingestion.source_files WHERE
        current_setting('sesvive.source_access',true)='*'
        OR scope=ANY(string_to_array(current_setting('sesvive.source_access',true), ','))
    """)
    op.execute("""
        CREATE OR REPLACE VIEW knowledge.current_entities AS
        SELECT e.*, f.scope, f.path FROM knowledge.entities e
        JOIN ingestion.authorized_files f ON f.id=e.file_id
        WHERE f.active AND f.error IS NULL AND f.digest=e.digest
    """)


def downgrade():
    raise RuntimeError("Source access controls require an explicit database maintenance procedure")
