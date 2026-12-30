"""Atomic PostgreSQL/pgvector store. Schema migration is an explicit operator step.

One schema holds one embedding contract. Build a new schema for a model/dimension
change; switch config after evaluating it. DSN is read only from the environment.
"""
from contextlib import contextmanager
import json
import os
import threading
import time

from backend.llm.ollama_manager import OllamaManager
import psycopg2
from psycopg2 import sql
from psycopg2.extras import Json, execute_values
from psycopg2.pool import ThreadedConnectionPool

from .chunking import Chunk
from .embeddings import embed_cached


def database_url():
    value = os.environ.get('RAG_DATABASE_URL')
    if not value:
        raise ValueError('Set RAG_DATABASE_URL for the PostgreSQL RAG backend')
    return value


@contextmanager
def connect(config):
    connection = psycopg2.connect(database_url(), connect_timeout=5, application_name='ratebook-rag-migrate')
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(sql.SQL('SET LOCAL search_path TO {}, public').format(sql.Identifier(config.postgres_schema)))
                cursor.execute("SET LOCAL statement_timeout = '60s'")
                yield cursor
    finally:
        connection.close()


def migrate(config):
    """Run only against a dedicated RAG database/schema using a migration role."""
    if not config.embedding_revision:
        raise ValueError('Set embedding_revision to the installed Ollama model digest before migrating')
    dimension = config.embedding_dimensions
    with connect(config) as cursor:
        cursor.execute('CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public')
        cursor.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sql.Identifier(config.postgres_schema)))
        cursor.execute('''CREATE TABLE IF NOT EXISTS state (
            key TEXT PRIMARY KEY, value TEXT NOT NULL
        )''')
        previous = _state(cursor, 'dimensions')
        if previous is not None and previous != str(dimension):
            raise ValueError('Schema dimensions differ; use a new postgres_schema')
        for key, value in {'dimensions': str(dimension), 'schema_version': '1',
                           'embedding_model': config.embedding_model, 'collection': config.collection,
                           'embedding_format': json.dumps([config.document_prefix, config.query_prefix]),
                           'embedding_revision': config.embedding_revision or 'unverified'}.items():
            previous = _state(cursor, key)
            if previous is not None and previous != value:
                raise ValueError(f'Schema {key} differs; use a new postgres_schema')
            cursor.execute('INSERT INTO state VALUES (%s, %s) ON CONFLICT (key) DO NOTHING', (key, value))
        # Dimensions are validated integers, not SQL supplied by an HTTP caller.
        cursor.execute(sql.SQL('''CREATE TABLE IF NOT EXISTS chunks (
            id TEXT PRIMARY KEY, project TEXT NOT NULL, path TEXT NOT NULL,
            text TEXT NOT NULL, metadata JSONB NOT NULL, embedding vector({}) NOT NULL
        )''').format(sql.Literal(dimension)))
        cursor.execute('''CREATE TABLE IF NOT EXISTS files (
            project TEXT NOT NULL, path TEXT NOT NULL, hash TEXT NOT NULL,
            parser TEXT NOT NULL, mtime_ns BIGINT, file_size BIGINT, PRIMARY KEY(project,path)
        )''')
        cursor.execute('ALTER TABLE files ADD COLUMN IF NOT EXISTS mtime_ns BIGINT')
        cursor.execute('ALTER TABLE files ADD COLUMN IF NOT EXISTS file_size BIGINT')
        cursor.execute('''CREATE TABLE IF NOT EXISTS embeddings (
            key TEXT PRIMARY KEY, vector JSONB NOT NULL
        )''')
        cursor.execute('CREATE INDEX IF NOT EXISTS chunks_project_path ON chunks(project,path)')
        if config.vector_search == 'hnsw':
            cursor.execute("SELECT extversion FROM pg_extension WHERE extname='vector'")
            if tuple(int(part) for part in cursor.fetchone()[0].split('.')[:2]) < (0, 8):
                raise ValueError('HNSW iterative scans require pgvector >= 0.8')
            cursor.execute('CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops)')
        # NOT NULL plus same vector column dimension enforce the retrieval contract.
        cursor.execute("INSERT INTO state VALUES ('generation', '0') ON CONFLICT DO NOTHING")
    return {'backend': 'postgres', 'schema': config.postgres_schema, 'dimensions': dimension, 'schema_version': 1}


def _state(cursor, key):
    cursor.execute('SELECT value FROM state WHERE key=%s', (key,))
    row = cursor.fetchone()
    return row[0] if row else None


class PostgresStore:
    def __init__(self, config, embedder=None):
        self.config, self.embedder = config, embedder
        self.lock = threading.RLock()
        self.ollama = OllamaManager(host=config.ollama_base_url, timeout=config.embedding_timeout)
        # Require a pinned model revision in the shared deployment; no implicit
        # model discovery/network call or schema creation during an HTTP request.
        self.revision = config.embedding_revision or ('test-embedder' if embedder else '')
        if not self.revision:
            raise ValueError('PostgreSQL backend requires embedding_revision (installed Ollama model digest)')
        self.pool = ThreadedConnectionPool(1, 8, dsn=database_url(), connect_timeout=5,
                                         application_name='ratebook-rag')
        try:
            with self.db() as cursor:
                expected = {'schema_version': '1', 'dimensions': str(config.embedding_dimensions),
                            'embedding_model': config.embedding_model, 'collection': config.collection,
                            'embedding_format': json.dumps([config.document_prefix, config.query_prefix])}
                for key, value in expected.items():
                    if _state(cursor, key) != value:
                        raise ValueError(f'PostgreSQL {key} mismatch; run python -m cli.rag_cli migrate or use a new schema')
                if _state(cursor, 'embedding_revision') != self.revision:
                    raise ValueError('Embedding revision differs; migrate with a pinned revision or use a new schema')
        except Exception:
            self.pool.closeall()
            raise

    @contextmanager
    def db(self):
        connection = self.pool.getconn()
        try:
            with connection:
                with connection.cursor() as cursor:
                    cursor.execute(sql.SQL('SET LOCAL search_path TO {}, public').format(sql.Identifier(self.config.postgres_schema)))
                    cursor.execute("SET LOCAL statement_timeout = '30s'")
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                    yield cursor
        finally:
            self.pool.putconn(connection)

    def close(self):
        self.pool.closeall()

    @contextmanager
    def writer_lock(self, waiting=None):
        # Session advisory lock serializes ingest across workers/hosts sharing this
        # schema. Reads remain available. Connection is dedicated until unlock.
        with self.lock:
            connection = self.pool.getconn()
            try:
                connection.autocommit = True
                with connection.cursor() as cursor:
                    while True:
                        cursor.execute('SELECT pg_try_advisory_lock(hashtextextended(%s,0))',
                                       ('ratebook-rag:' + self.config.postgres_schema,))
                        if cursor.fetchone()[0]:break
                        if waiting:waiting()
                        time.sleep(0.5)
                    try:
                        yield
                    finally:
                        cursor.execute('SELECT pg_advisory_unlock(hashtextextended(%s,0))',
                                       ('ratebook-rag:' + self.config.postgres_schema,))
            finally:
                connection.autocommit = False
                self.pool.putconn(connection)

    def embed(self, texts, purpose='document'):
        def load(keys):
            if not keys:
                return {}
            with self.db() as cursor:
                cursor.execute('SELECT key,vector FROM embeddings WHERE key=ANY(%s)', (list(keys),))
                return dict(cursor.fetchall())

        def save(updates):
            if any(len(v) != self.config.embedding_dimensions for v in updates.values()):
                raise ValueError('Embedding dimensions differ from PostgreSQL schema')
            with self.db() as cursor:
                execute_values(cursor, 'INSERT INTO embeddings VALUES %s ON CONFLICT (key) DO NOTHING',
                               [(key, Json(vector)) for key, vector in updates.items()])

        return embed_cached(self.config, self.revision, self.embedder, self.ollama, texts, load, save, purpose)

    def file_state(self):
        with self.db() as cursor:
            cursor.execute('SELECT project,path,hash,parser FROM files')
            return {(p, f): (h, v) for p, f, h, v in cursor.fetchall()}

    def file_freshness(self):
        with self.db() as cursor:
            cursor.execute('SELECT project,path,hash,parser,mtime_ns,file_size FROM files')
            return {(p,path):(digest,parser,mtime_ns,file_size)
                    for p,path,digest,parser,mtime_ns,file_size in cursor.fetchall()}

    @staticmethod
    def _bump(cursor):
        cursor.execute("UPDATE state SET value=(value::bigint+1)::text WHERE key='generation'")

    def counts(self):
        with self.db() as cursor:
            cursor.execute('SELECT (SELECT count(*) FROM files), (SELECT count(*) FROM chunks)')
            files, chunks = cursor.fetchone()
            return {'files': files, 'chunks': chunks}

    def generation(self):
        with self.db() as cursor:
            return _state(cursor, 'generation')

    def chunks(self, projects=None):
        with self.db() as cursor:
            cursor.execute('SELECT id,text,metadata FROM chunks' + (' WHERE project=ANY(%s)' if projects is not None else ''),
                           (list(projects),) if projects is not None else ())
            return [Chunk(text, metadata, identifier) for identifier, text, metadata in cursor.fetchall()]

    def touch_file(self, project, path, stat):
        with self.db() as cursor:
            cursor.execute('UPDATE files SET mtime_ns=%s,file_size=%s WHERE project=%s AND path=%s',
                           (stat.st_mtime_ns,stat.st_size,project,path))
            cursor.execute('''UPDATE chunks SET metadata=metadata || %s::jsonb
                WHERE project=%s AND path=%s AND
                (metadata->>'mtime_ns' IS DISTINCT FROM %s OR metadata->>'file_size' IS DISTINCT FROM %s)''',
                (Json({'mtime_ns': stat.st_mtime_ns, 'file_size': stat.st_size}), project, path,
                 str(stat.st_mtime_ns), str(stat.st_size)))
            if cursor.rowcount:
                self._bump(cursor)

    def replace_file(self, project, path, file_hash, parser, chunks, mtime_ns=None, file_size=None):
        vectors = self.embed([c.meta.get('preamble', '') + '\n' + c.text for c in chunks]) if chunks else []
        if chunks:
            mtime_ns=chunks[0].meta.get('mtime_ns',mtime_ns)
            file_size=chunks[0].meta.get('file_size',file_size)
        with self.db() as cursor:
            # Vectors and authoritative chunks/manifest change in ONE transaction.
            cursor.execute('DELETE FROM chunks WHERE project=%s AND path=%s', (project, path))
            if chunks:
                execute_values(cursor, 'INSERT INTO chunks (id,project,path,text,metadata,embedding) VALUES %s',
                               [(c.id, project, path, c.text, Json(c.meta), json.dumps(v)) for c, v in zip(chunks, vectors)],
                               template='(%s,%s,%s,%s,%s,%s::vector)')
            cursor.execute('''INSERT INTO files(project,path,hash,parser,mtime_ns,file_size) VALUES (%s,%s,%s,%s,%s,%s)
                              ON CONFLICT (project,path) DO UPDATE SET hash=EXCLUDED.hash,parser=EXCLUDED.parser,
                              mtime_ns=EXCLUDED.mtime_ns,file_size=EXCLUDED.file_size''',
                           (project, path, file_hash, parser, mtime_ns, file_size))
            self._bump(cursor)

    def delete_file(self, project, path):
        with self.db() as cursor:
            cursor.execute('DELETE FROM chunks WHERE project=%s AND path=%s', (project, path))
            cursor.execute('DELETE FROM files WHERE project=%s AND path=%s', (project, path))
            self._bump(cursor)

    def semantic_search(self, vector, identifiers, limit, max_distance):
        if len(vector) != self.config.embedding_dimensions:
            raise ValueError('Query vector dimensions differ from PostgreSQL schema')
        if not identifiers:
            return []
        # Filter BEFORE exact ranking. This deliberately guarantees filtered recall
        # for the current team corpus instead of claiming untuned ANN recall.
        # Exact search is the default for team corpora. Optional HNSW uses
        # iterative scans to reduce under-filling, with measured approximate recall.
        with self.db() as cursor:
            if self.config.vector_search == 'exact':
                cursor.execute('SET LOCAL enable_indexscan = off')
            else:
                cursor.execute("SET LOCAL hnsw.iterative_scan = 'strict_order'")
                cursor.execute('SET LOCAL hnsw.ef_search = %s', (self.config.hnsw_ef_search,))
            cursor.execute('''SELECT id, embedding <=> %s::vector AS distance
                              FROM chunks WHERE id=ANY(%s)
                              ORDER BY embedding <=> %s::vector LIMIT %s''',
                           (json.dumps(vector), list(identifiers), json.dumps(vector), limit))
            return [(identifier, float(distance)) for identifier, distance in cursor.fetchall()
                    if distance <= max_distance]
