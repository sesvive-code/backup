"""Shared database and environment configuration."""

import os
from pathlib import Path

import psycopg
from psycopg import sql
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

DOCUMENT_FOLDERS = ("ratebooks", "rating_docs")
FOLDERS = (*DOCUMENT_FOLDERS, "pc_code")
CHUNK_TABLES = {"ratebooks": "ratebook_chunks", "rating_docs": "rating_doc_chunks", "pc_code": "pc_code_chunks"}
EMBED_DIM = 768
INDEX_LOCK_ID = 624075303
INDEX_WORKER_LOCKS = {"ratebooks": 624075304, "rating_docs": 624075305, "pc_code": 624075306}
INDEX_EMPTY = {"error": "INDEX_EMPTY", "message": "No documents are indexed yet."}
DATA_DIR = Path(os.getenv("RAG_DATA_DIR") or Path(__file__).parent / "data")
PC_CODE_DIR = Path(os.getenv("PC_CODE_DIR") or DATA_DIR / "PC")


def connect(*, read_only=True):
    # libpq reads PGHOST, PGPORT, PGDATABASE, PGUSER and PGPASSWORD.
    return psycopg.connect(
        "" if read_only else os.getenv("RAG_INDEX_DATABASE_URL", ""),
        autocommit=not read_only,
        connect_timeout=5,
        **({"options": "-c default_transaction_read_only=on -c statement_timeout=30000"}
           if read_only else {}),
    )


def chunk_relation(conn, folder=None):
    split_storage = conn.execute("SELECT to_regclass('rag_chunks') IS NOT NULL").fetchone()[0]
    name = CHUNK_TABLES.get(folder, "rag_chunks") if split_storage else "chunks"
    if folder == "pc_code" and split_storage and not conn.execute(
        "SELECT to_regclass('pc_code_chunks') IS NOT NULL"
    ).fetchone()[0]:
        name = "rag_chunks"
    return sql.Identifier(name)


def indexed_files(conn, folder=None):
    return conn.execute(
        sql.SQL("""SELECT f.path, count(c.id) FROM indexed_files f
           LEFT JOIN {} c ON c.path = f.path
           WHERE split_part(f.path, '/', 1) = ANY(%s)
             AND (%s::text IS NULL OR split_part(f.path, '/', 1) = %s)
           GROUP BY f.path ORDER BY f.path""").format(chunk_relation(conn, folder)),
        (list(FOLDERS), folder, folder),
    ).fetchall()


def has_chunks(conn):
    return conn.execute(
        sql.SQL("SELECT EXISTS (SELECT 1 FROM {})").format(chunk_relation(conn))
    ).fetchone()[0]


def active_index_workers(conn):
    ids = conn.execute(
        """SELECT objid::bigint FROM pg_locks
           WHERE locktype = 'advisory' AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
           AND classid = 0 AND objid = ANY(%s::oid[]) AND objsubid = 1 AND granted""",
        ([INDEX_LOCK_ID, *INDEX_WORKER_LOCKS.values()],),
    ).fetchall()
    locked = {id_ for id_, in ids}
    return {folder: lock in locked or INDEX_LOCK_ID in locked for folder, lock in INDEX_WORKER_LOCKS.items()}


def read_index_status(conn, workers=None):
    active = any((active_index_workers(conn) if workers is None else workers).values())
    counts = {folder: {"chunks": 0, "files": 0} for folder in FOLDERS}
    status = dict(total_chunks=0, total_files=0, per_folder_counts=counts,
                  last_indexed_at=None, indexing_in_progress=active, healthy=False)
    try:
        chunks = conn.execute(sql.SQL("SELECT folder, count(*) FROM {} GROUP BY folder")
                              .format(chunk_relation(conn))).fetchall()
        files = conn.execute(
            """SELECT split_part(path, '/', 1), count(*), max((to_jsonb(f)->>'indexed_at')::timestamptz)
               FROM indexed_files f GROUP BY 1"""
        ).fetchall()
    except psycopg.errors.UndefinedTable:
        return status
    for folder, count in chunks:
        if folder in counts:
            counts[folder]["chunks"] = count
    for folder, count, timestamp in files:
        if folder in counts:
            counts[folder]["files"] = count
    latest = max((stamp for folder, _, stamp in files if folder in counts and stamp), default=None)
    return {**status, "total_chunks": sum(value["chunks"] for value in counts.values()),
            "total_files": sum(value["files"] for value in counts.values()),
            "last_indexed_at": latest.isoformat() if latest else None, "healthy": True}
