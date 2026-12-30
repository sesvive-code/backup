from alembic import context
from app.database import engine

if context.is_offline_mode():
    raise RuntimeError("This migration requires a PostgreSQL connection")
with engine.connect() as connection:
    context.configure(connection=connection, version_table="sesvive_alembic_version")
    with context.begin_transaction():
        context.run_migrations()
