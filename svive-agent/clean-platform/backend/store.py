import os
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

SCHEMA = """
CREATE SCHEMA IF NOT EXISTS ratebook_platform;
CREATE TABLE IF NOT EXISTS ratebook_platform.files (
 folder text NOT NULL, path text NOT NULL, profile text NOT NULL, digest text NOT NULL,
 version_time timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(folder,path,profile)
);
CREATE TABLE IF NOT EXISTS ratebook_platform.chunks (
 folder text NOT NULL, path text NOT NULL, profile text NOT NULL, location text NOT NULL,
 body text NOT NULL, embedding vector NOT NULL,
 terms tsvector GENERATED ALWAYS AS (to_tsvector('simple',left(body,16000))) STORED,
 PRIMARY KEY(folder,path,profile,location),
 FOREIGN KEY(folder,path,profile) REFERENCES ratebook_platform.files ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS platform_terms ON ratebook_platform.chunks USING gin(terms);
CREATE TABLE IF NOT EXISTS ratebook_platform.jobs (
 id uuid PRIMARY KEY, folder text NOT NULL, state text NOT NULL, actor text NOT NULL,
 completed integer NOT NULL DEFAULT 0, failed jsonb NOT NULL DEFAULT '[]',
 started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz
);
CREATE TABLE IF NOT EXISTS ratebook_platform.plans (
 id uuid PRIMARY KEY, artifact jsonb NOT NULL, digest text NOT NULL, author text NOT NULL,
 state text NOT NULL DEFAULT 'pending', reviewer text, reviewed_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 CHECK (state IN ('pending','approved','rejected'))
);
"""


@contextmanager
def db():
    with psycopg.connect(os.getenv("PLATFORM_DATABASE_URL") or os.getenv("RAG_INDEX_DATABASE_URL", ""),
                         connect_timeout=5, row_factory=dict_row) as connection:
        yield connection


def migrate():
    with db() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(624075401)")
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        conn.execute(SCHEMA)
