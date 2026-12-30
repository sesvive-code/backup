"""Chat persistence and read-only document browsing for the local UI."""

import os
from contextlib import contextmanager
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from db import chunk_relation, connect, indexed_files

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS agent_chats (
        id UUID PRIMARY KEY, title TEXT NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS agent_chat_turns (
        id UUID PRIMARY KEY, chat_id UUID NOT NULL REFERENCES agent_chats(id),
        question TEXT NOT NULL, result JSONB NOT NULL, model TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE INDEX IF NOT EXISTS agent_chat_turns_history
       ON agent_chat_turns (chat_id, created_at, id)""",
    """CREATE TABLE IF NOT EXISTS agent_feedback (
        turn_id UUID PRIMARY KEY REFERENCES agent_chat_turns(id),
        vote SMALLINT NOT NULL CHECK (vote IN (-1, 1)),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS ratebook_migration_plans (
        id UUID PRIMARY KEY, artifact JSONB NOT NULL, digest TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        decision TEXT CHECK (decision IN ('approved', 'rejected')),
        reviewer TEXT, decided_at TIMESTAMPTZ
    )""",
)


@contextmanager
def history_connection():
    with psycopg.connect(
        os.getenv("CHAT_DATABASE_URL", ""), connect_timeout=3,
        options="-c statement_timeout=5000 -c lock_timeout=3000", row_factory=dict_row,
    ) as conn:
        yield conn


def init_history():
    with history_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (624075301,))
        for statement in SCHEMA:
            conn.execute(statement)


def save_turn(chat_id, turn):
    with history_connection() as conn:
        conn.execute(
            """INSERT INTO agent_chats (id, title) VALUES (%s, %s)
               ON CONFLICT (id) DO UPDATE SET updated_at = now()""",
            (UUID(chat_id), " ".join(turn["question"].split())[:100]),
        )
        conn.execute(
            """INSERT INTO agent_chat_turns (id, chat_id, question, result, model)
               VALUES (%s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
            (UUID(turn["id"]), UUID(chat_id), turn["question"], Jsonb(turn["result"]), turn["model"]),
        )


def list_chats():
    with history_connection() as conn:
        return conn.execute(
            """SELECT id::text, title, updated_at FROM agent_chats
               ORDER BY updated_at DESC, id LIMIT 100"""
        ).fetchall()


def load_turns(chat_id):
    with history_connection() as conn:
        return conn.execute(
            """SELECT t.id::text, t.question, t.result, t.model, f.vote, true AS saved
               FROM agent_chat_turns t LEFT JOIN agent_feedback f ON f.turn_id = t.id
               WHERE t.chat_id = %s ORDER BY t.created_at, t.id""", (UUID(chat_id),),
        ).fetchall()


def save_feedback(turn_id, vote):
    if vote not in (-1, 1):
        raise ValueError("Select thumbs up or thumbs down.")
    with history_connection() as conn:
        conn.execute(
            """INSERT INTO agent_feedback (turn_id, vote) VALUES (%s, %s)
               ON CONFLICT (turn_id) DO UPDATE SET vote = EXCLUDED.vote, updated_at = now()""",
            (UUID(turn_id), vote),
        )


def browse_files(folder):
    with connect() as conn:
        return indexed_files(conn, folder)


def stage_migration(plan_id, artifact, digest):
    init_history()
    with history_connection() as conn:
        conn.execute("INSERT INTO ratebook_migration_plans (id, artifact, digest) VALUES (%s,%s,%s)",
                     (plan_id, Jsonb(artifact), digest))


def migration_plan(plan_id):
    with history_connection() as conn:
        return conn.execute("SELECT * FROM ratebook_migration_plans WHERE id = %s", (plan_id,)).fetchone()


def decide_migration(plan_id, digest, decision, reviewer):
    with history_connection() as conn:
        return conn.execute(
            """UPDATE ratebook_migration_plans SET decision=%s, reviewer=%s, decided_at=now()
               WHERE id=%s AND digest=%s AND decision IS NULL RETURNING *""",
            (decision, reviewer, plan_id, digest),
        ).fetchone()


def browse_chunks(path, offset):
    with connect() as conn:
        return conn.execute(
            sql.SQL("""SELECT id, file_name, path, location, left(content, 12000) AS content
               FROM {} WHERE path = %s ORDER BY id LIMIT %s OFFSET %s""").format(
                chunk_relation(conn, path.split("/", 1)[0])
            ),
            (path, 21, offset),
        ).fetchall()
