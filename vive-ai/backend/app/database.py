from contextvars import ContextVar

from sqlalchemy import create_engine, event, text

from .config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True,
                       connect_args={"connect_timeout": 4, "options": "-c statement_timeout=120000"})
source_access = ContextVar("source_access", default="*")


@event.listens_for(engine, "begin")
def set_source_access(connection):
    connection.exec_driver_sql("SELECT set_config('sesvive.source_access', %s, true)", (source_access.get(),))


def query(conn, sql, **params):
    return conn.execute(text(sql), params)


def rows(conn, sql, **params):
    return [dict(row) for row in query(conn, sql, **params).mappings()]


def one(conn, sql, **params):
    row = query(conn, sql, **params).mappings().first()
    return dict(row) if row else None
