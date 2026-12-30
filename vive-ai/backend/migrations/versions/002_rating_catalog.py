from alembic import op

revision = "002_rating_catalog"
down_revision = "001_workspace"

VIEWS = {
    "ratebook_editions": "ratebook",
    "rate_table_definitions": "table_definition",
    "rate_routine_steps": "step",
    "parameter_sets": "parameter_set",
    "parameters": "parameter",
    "products": "product",
    "coverages": "coverage",
    "policy_lines": "policy_line",
    "territory_mappings": "territory",
}


def upgrade():
    for name, kind in VIEWS.items():
        op.execute(f"CREATE VIEW rating.{name} AS SELECT * FROM knowledge.current_entities WHERE kind='{kind}'")
    op.execute("""
        INSERT INTO knowledge.references(source_id,target_kind,target_ref,relation,certainty)
        SELECT id,'policy_line_code',data->>'PolicyLine','applies_to','export_reference'
        FROM knowledge.entities WHERE kind='ratebook' AND nullif(data->>'PolicyLine','') IS NOT NULL
        ON CONFLICT DO NOTHING
    """)
    op.execute("""
        CREATE VIEW agent.executions AS SELECT id,owner,status,input,result,error,done,total,
               created_at,updated_at FROM ingestion.jobs WHERE kind='agent'
    """)


def downgrade():
    raise RuntimeError("Destructive downgrade requires an explicit database maintenance procedure")
