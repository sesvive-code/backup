"""SQLite manifest/caches plus a versioned Chroma collection; no legacy-index deletion."""
from contextlib import contextmanager
import hashlib
import json
import sqlite3
import threading
import time
import ollama
from .chunking import Chunk


class Store:
    def __init__(self,config,embedder=None):
        import chromadb
        self.config=config
        config.directory.mkdir(parents=True,exist_ok=True)
        self.path=config.directory/'manifest.sqlite3'
        self.lock=threading.RLock()
        self.embedder=embedder
        self.ollama = ollama.Client(timeout=config.embedding_timeout)
        revision=config.embedding_revision or ('test-embedder' if embedder else '')
        if not revision:
            try:
                candidates=self.ollama.list().models
                found=next((m for m in candidates if m.model in {config.embedding_model,config.embedding_model+':latest'}),None)
                if found:revision=found.digest or ''
            except (OSError,ConnectionError):pass
        with self.db() as db:
            old=db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='state'").fetchone()
            previous=db.execute("SELECT value FROM state WHERE key='embedding_revision'").fetchone() if old else None
            if previous and revision and previous[0]!=revision:
                chunks_table=db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='chunks'").fetchone()
                populated=db.execute('SELECT count(*) FROM chunks').fetchone()[0] if chunks_table else 0
                # An empty/offline-created manifest has no vectors to mix. It can
                # safely adopt the installed model digest on first real indexing.
                if populated:
                    raise ValueError('Embedding revision changed. Use a new index directory and collection.')
            self.revision=revision or (previous[0] if previous else 'unverified')
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS files(project TEXT,path TEXT,hash TEXT,parser TEXT,PRIMARY KEY(project,path));
                CREATE TABLE IF NOT EXISTS chunks(id TEXT PRIMARY KEY,project TEXT,path TEXT,text TEXT,metadata TEXT);
                CREATE TABLE IF NOT EXISTS embeddings(key TEXT PRIMARY KEY,vector TEXT);
                CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY,value TEXT);
            ''')
            embedding_format = json.dumps([config.document_prefix, config.query_prefix])
            old_format = db.execute("SELECT value FROM state WHERE key='embedding_format'").fetchone()
            existing_files = db.execute('SELECT count(*) FROM files').fetchone()[0]
            if (old_format and old_format[0] != embedding_format) or (not old_format and existing_files):
                raise ValueError('Embedding task prefixes changed. Use a new index directory and reindex.')
            db.execute("INSERT OR IGNORE INTO state VALUES('embedding_format',?)", (embedding_format,))
            previous=db.execute("SELECT value FROM state WHERE key='embedding_model'").fetchone()
            if previous and previous[0]!=config.embedding_model:
                raise ValueError('Embedding model differs from manifest. Use a new index directory/collection.')
            db.execute("INSERT OR IGNORE INTO state VALUES('embedding_model',?)",(config.embedding_model,))
            db.execute("INSERT OR REPLACE INTO state VALUES('embedding_revision',?)",(self.revision,))
        from chromadb.config import Settings
        self.client=chromadb.PersistentClient(path=str(config.directory/'chroma'),settings=Settings(anonymized_telemetry=False))
        self.collection=self.client.get_or_create_collection(config.collection,embedding_function=None,
                                                              metadata={'hnsw:space':'cosine','embedding_model':config.embedding_model})
        if self.collection.metadata.get('embedding_model')!=config.embedding_model:
            raise ValueError('Chroma embedding model mismatch; create a new collection.')

    @contextmanager
    def db(self):
        connection=sqlite3.connect(self.path,timeout=30)
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback();raise
        finally:connection.close()

    def embed(self, texts, purpose='document'):
        from .embeddings import embed_cached

        def load(keys):
            cached = {}
            with self.db() as db:
                for key in keys:
                    row = db.execute('SELECT vector FROM embeddings WHERE key=?', (key,)).fetchone()
                    if row:
                        cached[key] = json.loads(row[0])
            return cached

        def save(updates):
            with self.db() as db:
                db.executemany('INSERT OR REPLACE INTO embeddings VALUES(?,?)',
                               [(key, json.dumps(vector)) for key, vector in updates.items()])

        return embed_cached(self.config, self.revision, self.embedder, self.ollama, texts, load, save, purpose)

    def file_state(self):
        with self.db() as db:return {(p,f):(h,v) for p,f,h,v in db.execute('SELECT * FROM files')}

    def touch_file(self,project,path,stat):
        """A file touched without content changes remains valid without re-embedding."""
        with self.db() as db:
            changed=False
            for identifier,raw in db.execute('SELECT id,metadata FROM chunks WHERE project=? AND path=?',(project,path)).fetchall():
                meta=json.loads(raw)
                if meta.get('mtime_ns')!=stat.st_mtime_ns or meta.get('file_size')!=stat.st_size:
                    meta.update(mtime_ns=stat.st_mtime_ns,file_size=stat.st_size)
                    db.execute('UPDATE chunks SET metadata=? WHERE id=?',(json.dumps(meta),identifier));changed=True
            if changed:db.execute("INSERT OR REPLACE INTO state VALUES('generation',?)",(str(time.time_ns()),))

    def chunks(self, projects=None):
        query = 'SELECT id,text,metadata FROM chunks'
        params = ()
        if projects is not None:
            params = tuple(projects)
            if not params:
                return []
            query += ' WHERE project IN (' + ','.join('?' for _ in params) + ')'
        with self.db() as db:
            rows = db.execute(query, params).fetchall()
        return [Chunk(text, json.loads(meta), identifier) for identifier, text, meta in rows]

    def replace_file(self,project,path,file_hash,parser,chunks):
        vectors=self.embed([c.meta.get('preamble','')+'\n'+c.text for c in chunks]) if chunks else []
        with self.db() as db:
            old=[row[0] for row in db.execute('SELECT id FROM chunks WHERE project=? AND path=?',(project,path))]
        # Upsert vectors first. Manifest is the authority; stale vectors are filtered out on reads.
        for start in range(0,len(chunks),32):
            batch=chunks[start:start+32]
            self.collection.upsert(ids=[c.id for c in batch],documents=[c.text for c in batch],
                metadatas=[{k:v for k,v in c.meta.items() if isinstance(v,(str,int,float,bool))} for c in batch],
                embeddings=vectors[start:start+32])
        with self.db() as db:
            db.execute('DELETE FROM chunks WHERE project=? AND path=?',(project,path))
            db.executemany('INSERT OR REPLACE INTO chunks VALUES(?,?,?,?,?)',
                           [(c.id,project,path,c.text,json.dumps(c.meta)) for c in chunks])
            db.execute('INSERT OR REPLACE INTO files VALUES(?,?,?,?)',(project,path,file_hash,parser))
            db.execute("INSERT OR REPLACE INTO state VALUES('generation',?)",(str(time.time_ns()),))
        obsolete=list(set(old)-{c.id for c in chunks})
        if obsolete:self.collection.delete(ids=obsolete)

    def delete_file(self,project,path):
        with self.db() as db:
            ids=[r[0] for r in db.execute('SELECT id FROM chunks WHERE project=? AND path=?',(project,path))]
            db.execute('DELETE FROM chunks WHERE project=? AND path=?',(project,path))
            db.execute('DELETE FROM files WHERE project=? AND path=?',(project,path))
            db.execute("INSERT OR REPLACE INTO state VALUES('generation',?)",(str(time.time_ns()),))
        if ids:self.collection.delete(ids=ids)

    def counts(self):
        with self.db() as db:
            files = db.execute('SELECT count(*) FROM files').fetchone()[0]
            chunks = db.execute('SELECT count(*) FROM chunks').fetchone()[0]
            return {'files': files, 'chunks': chunks}

    def generation(self):
        with self.db() as db:
            row=db.execute("SELECT value FROM state WHERE key='generation'").fetchone()
            return row[0] if row else '0'


def create_store(config, embedder=None):
    if config.backend == 'postgres':
        from .postgres import PostgresStore
        return PostgresStore(config, embedder)
    return Store(config, embedder)
