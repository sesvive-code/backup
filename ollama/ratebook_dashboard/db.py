"""SQLite schema and bounded query helpers for the local ratebook dashboard."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .config import DATABASE_PATH


SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS ratebooks (
    id INTEGER PRIMARY KEY,
    source_path TEXT NOT NULL UNIQUE,
    file_name TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    modified_ns INTEGER NOT NULL,
    size_bytes INTEGER NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    version TEXT NOT NULL DEFAULT '',
    line_of_business TEXT NOT NULL DEFAULT '',
    policy_line TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT '',
    jurisdiction TEXT NOT NULL DEFAULT '',
    effective_date TEXT NOT NULL DEFAULT '',
    expiration_date TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    scanned_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS rate_tables (
    id INTEGER PRIMARY KEY,
    ratebook_id INTEGER NOT NULL REFERENCES ratebooks(id) ON DELETE CASCADE,
    public_id TEXT NOT NULL DEFAULT '',
    code TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    dimensions_json TEXT NOT NULL DEFAULT '[]',
    factors_json TEXT NOT NULL DEFAULT '[]',
    based_on TEXT NOT NULL DEFAULT '',
    row_count INTEGER NOT NULL DEFAULT 0,
    complexity REAL NOT NULL DEFAULT 0,
    UNIQUE(ratebook_id, public_id)
);
CREATE TABLE IF NOT EXISTS table_rows (
    id INTEGER PRIMARY KEY,
    table_id INTEGER NOT NULL REFERENCES rate_tables(id) ON DELETE CASCADE,
    row_index INTEGER NOT NULL,
    dimensions_json TEXT NOT NULL,
    factor_values_json TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    row_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS routines (
    id INTEGER PRIMARY KEY,
    ratebook_id INTEGER NOT NULL REFERENCES ratebooks(id) ON DELETE CASCADE,
    public_id TEXT NOT NULL DEFAULT '',
    code TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    inputs_json TEXT NOT NULL DEFAULT '[]',
    outputs_json TEXT NOT NULL DEFAULT '[]',
    UNIQUE(ratebook_id, public_id)
);
CREATE TABLE IF NOT EXISTS routine_steps (
    id INTEGER PRIMARY KEY,
    routine_id INTEGER NOT NULL REFERENCES routines(id) ON DELETE CASCADE,
    sort_order INTEGER NOT NULL,
    step_type TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    expression TEXT NOT NULL DEFAULT '',
    conditions_json TEXT NOT NULL DEFAULT '[]',
    tables_json TEXT NOT NULL DEFAULT '[]',
    factors_json TEXT NOT NULL DEFAULT '[]',
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(routine_id, sort_order)
);
CREATE TABLE IF NOT EXISTS factors (
    id INTEGER PRIMARY KEY,
    ratebook_id INTEGER NOT NULL REFERENCES ratebooks(id) ON DELETE CASCADE,
    table_id INTEGER REFERENCES rate_tables(id) ON DELETE CASCADE,
    routine_id INTEGER REFERENCES routines(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    data_type TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'factor',
    min_value REAL,
    max_value REAL,
    mean_value REAL,
    stddev REAL,
    value_count INTEGER NOT NULL DEFAULT 0,
    UNIQUE(ratebook_id, table_id, routine_id, name, role)
);
CREATE TABLE IF NOT EXISTS "references" (
    id INTEGER PRIMARY KEY,
    ratebook_id INTEGER NOT NULL REFERENCES ratebooks(id) ON DELETE CASCADE,
    routine_id INTEGER REFERENCES routines(id) ON DELETE CASCADE,
    step_id INTEGER REFERENCES routine_steps(id) ON DELETE CASCADE,
    table_id INTEGER REFERENCES rate_tables(id) ON DELETE CASCADE,
    factor_id INTEGER REFERENCES factors(id) ON DELETE CASCADE,
    reference_type TEXT NOT NULL,
    target_name TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS parse_warnings (
    id INTEGER PRIMARY KEY,
    ratebook_id INTEGER REFERENCES ratebooks(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    tag TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL,
    context_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS explain_cache (
    input_hash TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    model TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    response TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_rate_tables_book ON rate_tables(ratebook_id);
CREATE INDEX IF NOT EXISTS idx_table_rows_table ON table_rows(table_id, row_index);
CREATE INDEX IF NOT EXISTS idx_routines_book ON routines(ratebook_id);
CREATE INDEX IF NOT EXISTS idx_steps_routine ON routine_steps(routine_id, sort_order);
CREATE INDEX IF NOT EXISTS idx_factors_book ON factors(ratebook_id);
CREATE INDEX IF NOT EXISTS idx_refs_target ON "references"(reference_type, target_name);
CREATE INDEX IF NOT EXISTS idx_warnings_file ON parse_warnings(file_path);
"""


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    db_path = Path(path or DATABASE_PATH).expanduser()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=60000")
    return conn


def initialize(path: str | Path | None = None) -> None:
    with connect(path) as conn:
        conn.executescript(SCHEMA)


@contextmanager
def database(path: str | Path | None = None):
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def all_rows(conn: sqlite3.Connection, sql: str, params=()) -> list[dict]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def one(conn: sqlite3.Connection, sql: str, params=()) -> dict | None:
    row = conn.execute(sql, params).fetchone()
    return dict(row) if row else None


def overview(conn: sqlite3.Connection) -> dict:
    counts = one(conn, """SELECT
        (SELECT count(*) FROM ratebooks) ratebooks,
        (SELECT count(*) FROM rate_tables) rate_tables,
        (SELECT count(*) FROM routines) routines,
        (SELECT count(*) FROM factors) factors,
        (SELECT count(DISTINCT state) FROM ratebooks WHERE state!='') states,
        (SELECT count(*) FROM table_rows) total_rows""") or {}
    counts["effective_coverage"] = all_rows(conn, """SELECT id,name,effective_date,expiration_date,status,state,line_of_business
        FROM ratebooks WHERE effective_date!='' ORDER BY effective_date""")
    return counts


def global_search(conn: sqlite3.Connection, query: str, limit: int = 30) -> list[dict]:
    needle = f"%{query.strip()}%"
    found = []
    queries = [
        ("Tables", "SELECT id,coalesce(code,'')||' · '||name label FROM rate_tables WHERE code LIKE ? OR name LIKE ? OR description LIKE ?"),
        ("Routines", "SELECT id,coalesce(code,'')||' · '||name label FROM routines WHERE code LIKE ? OR name LIKE ? OR description LIKE ?"),
        ("Factors", "SELECT id,coalesce(name,'')||' · '||data_type label FROM factors WHERE name LIKE ? OR data_type LIKE ?"),
    ]
    for kind, sql in queries:
        for row in conn.execute(sql + " LIMIT ?", (*([needle] * sql.count("?")), limit)):
            found.append({"type": kind, "id": row[0], "label": row[1]})
    return found[:limit]
