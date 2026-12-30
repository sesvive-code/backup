"""Real PostgreSQL tests, opt-in with a dedicated RAG_TEST_DATABASE_URL.

Creates and drops only a randomly named test schema. Never use the application
schema/production DSN. No Ollama server required: deterministic fixture embedder.
"""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from rag.config import Config
from rag.ingestion import sync
from rag.retrieval import Retriever
from tests.test_rag import embed


@unittest.skipUnless(os.environ.get('RAG_TEST_DATABASE_URL'), 'Set RAG_TEST_DATABASE_URL to an isolated PostgreSQL/pgvector database')
class PostgresTests(unittest.TestCase):
    def setUp(self):
        from rag.postgres import PostgresStore, migrate
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sources = self.root / 'sources'
        self.sources.mkdir()
        (self.sources / 'notes.md').write_text('# Rating\nA parameter set supplies rating context.\n')
        self.config = Config(backend='postgres', postgres_schema='rag_test_' + uuid.uuid4().hex,
                             embedding_dimensions=32, embedding_revision='test-embedder',
                             projects={'rating_docs': str(self.sources)}, auto_refresh=False,
                             max_vector_distance=.8)
        self.env = patch.dict(os.environ, {'RAG_DATABASE_URL': os.environ['RAG_TEST_DATABASE_URL']})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.drop_schema)
        migrate(self.config)
        self.store = PostgresStore(self.config, embed)
        self.addCleanup(self.store.close)

    def drop_schema(self):
        import psycopg2
        from psycopg2 import sql
        with psycopg2.connect(os.environ['RAG_TEST_DATABASE_URL']) as connection:
            with connection.cursor() as cursor:
                cursor.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(self.config.postgres_schema)))

    def test_lifecycle_hybrid_and_deletion(self):
        first = sync(self.store)
        self.assertFalse(first['errors'], first)
        self.assertEqual(first['added'], 1)
        self.assertEqual(sync(self.store)['unchanged'], 1)
        result = Retriever(self.store).search('parameter set rating context')
        self.assertTrue(result['hits'])
        self.assertTrue(any(h.get('semantic') for h in result['hits']), result['notices'])
        self.assertEqual(result['mode'], 'hybrid')
        generation = self.store.generation()
        path = self.sources / 'notes.md'
        path.write_text('# Updated\nDriverAgeFactor rating rules.\n')
        self.assertEqual(sync(self.store)['updated'], 1)
        self.assertNotEqual(self.store.generation(), generation)
        path.unlink()
        self.assertEqual(sync(self.store)['deleted'], 1)
        self.assertEqual(self.store.chunks(), [])

    def test_atomic_rollback_and_scoped_vectors(self):
        sync(self.store)
        old = self.store.chunks()
        # A bad metadata value makes the insert fail after DELETE, proving the
        # transaction restores old evidence and its vectors together.
        from rag.chunking import Chunk
        invalid = Chunk('bad', {'nonserializable': object()}, 'bad-id')
        with self.assertRaises(TypeError):
            self.store.replace_file('rating_docs', 'notes.md', 'newhash', 'parser', [invalid])
        self.assertEqual([c.id for c in self.store.chunks()], [c.id for c in old])
        self.assertEqual(self.store.semantic_search(embed(['rating'])[0], ['missing-id'], 5, 2), [])

    def test_parallel_writer_rejected_and_hnsw_query(self):
        from rag.postgres import PostgresStore
        other = PostgresStore(self.config, embed)
        try:
            with self.store.writer_lock():
                with self.assertRaises(RuntimeError):
                    with other.writer_lock():
                        self.fail('Concurrent writer was allowed')
            sync(self.store)
            self.config.vector_search = 'hnsw'
            from rag.postgres import migrate
            migrate(self.config)
            self.assertTrue(Retriever(self.store).search('parameter set')['hits'])
        finally:
            other.close()

    def test_runtime_role_can_search_but_cannot_mutate_sources(self):
        import psycopg2
        from psycopg2 import sql
        from rag.postgres import PostgresStore
        sync(self.store)
        role = 'rag_app_test_' + uuid.uuid4().hex[:12]
        dsn = os.environ['RAG_TEST_DATABASE_URL']
        runtime = None
        try:
            with psycopg2.connect(dsn) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(sql.SQL('CREATE ROLE {} LOGIN').format(sql.Identifier(role)))
                    cursor.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(
                        sql.Identifier(self.config.postgres_schema), sql.Identifier(role)))
                    cursor.execute(sql.SQL('GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}').format(
                        sql.Identifier(self.config.postgres_schema), sql.Identifier(role)))
                    cursor.execute(sql.SQL('GRANT INSERT ON {}.embeddings TO {}').format(
                        sql.Identifier(self.config.postgres_schema), sql.Identifier(role)))
            from psycopg2.extensions import make_dsn
            runtime_dsn = make_dsn(dsn, user=role)
            with patch.dict(os.environ, {'RAG_DATABASE_URL': runtime_dsn}):
                runtime = PostgresStore(self.config, embed)
                result = Retriever(runtime).search('parameter set contextual values')
                self.assertTrue(result['hits'])
                with self.assertRaises(psycopg2.errors.InsufficientPrivilege):
                    runtime.delete_file('rating_docs', 'notes.md')
        finally:
            if runtime:
                runtime.close()
            with psycopg2.connect(dsn) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(sql.SQL('DROP OWNED BY {}').format(sql.Identifier(role)))
                    cursor.execute(sql.SQL('DROP ROLE {}').format(sql.Identifier(role)))

    def test_revision_and_dimension_contract(self):
        from dataclasses import replace
        from rag.postgres import PostgresStore, migrate
        with self.assertRaises(ValueError):
            PostgresStore(replace(self.config, embedding_revision='different'), embed)
        with self.assertRaises(ValueError):
            migrate(replace(self.config, embedding_dimensions=64))


if __name__ == '__main__':
    unittest.main()
