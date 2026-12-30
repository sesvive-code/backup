"""SQLite manifest/caches plus a versioned Chroma collection; no legacy-index deletion."""
from contextlib import contextmanager
import hashlib
import json
import sqlite3
import threading
import time
from backend.llm.ollama_manager import OllamaManager
from .chunking import Chunk, VERSION


class Store:
    def __init__(self,config,embedder=None):
        import chromadb
        self.config=config
        config.directory.mkdir(parents=True,exist_ok=True)
        self.path=config.directory/'manifest.sqlite3'
        self.lock=threading.RLock()
        self.vector_lock=threading.Lock()
        self.embedder=embedder
        self.ollama = OllamaManager(host=config.ollama_base_url, timeout=config.embedding_timeout)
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
                CREATE TABLE IF NOT EXISTS files(project TEXT,path TEXT,hash TEXT,parser TEXT,mtime_ns INTEGER,file_size INTEGER,
                    chunk_ids_json TEXT NOT NULL DEFAULT '[]',embedding_model TEXT NOT NULL DEFAULT '',
                    chunking_version TEXT NOT NULL DEFAULT '',PRIMARY KEY(project,path));
                CREATE TABLE IF NOT EXISTS chunks(id TEXT PRIMARY KEY,project TEXT,path TEXT,text TEXT,metadata TEXT);
                CREATE TABLE IF NOT EXISTS embeddings(key TEXT PRIMARY KEY,vector TEXT);
                CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY,value TEXT);
                CREATE TABLE IF NOT EXISTS ratebook_books(project TEXT,path TEXT,file_hash TEXT,metadata_json TEXT,PRIMARY KEY(project,path));
                CREATE TABLE IF NOT EXISTS ratebook_tables(project TEXT,path TEXT,table_code TEXT,name TEXT,metadata_json TEXT,
                    row_count INTEGER,PRIMARY KEY(project,path,table_code));
                CREATE TABLE IF NOT EXISTS ratebook_rows(project TEXT,path TEXT,table_code TEXT,row_index INTEGER,values_json TEXT,
                    PRIMARY KEY(project,path,table_code,row_index));
                CREATE TABLE IF NOT EXISTS ratebook_routines(project TEXT,path TEXT,routine_code TEXT,name TEXT,metadata_json TEXT,
                    PRIMARY KEY(project,path,routine_code));
            ''')
            file_columns={row[1] for row in db.execute('PRAGMA table_info(files)')}
            if 'mtime_ns' not in file_columns:
                db.execute('ALTER TABLE files ADD COLUMN mtime_ns INTEGER')
            if 'file_size' not in file_columns:
                db.execute('ALTER TABLE files ADD COLUMN file_size INTEGER')
            if 'chunk_ids_json' not in file_columns:
                db.execute("ALTER TABLE files ADD COLUMN chunk_ids_json TEXT NOT NULL DEFAULT '[]'")
            if 'embedding_model' not in file_columns:
                db.execute("ALTER TABLE files ADD COLUMN embedding_model TEXT NOT NULL DEFAULT ''")
            if 'chunking_version' not in file_columns:
                db.execute("ALTER TABLE files ADD COLUMN chunking_version TEXT NOT NULL DEFAULT ''")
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
            configuration={'hnsw':{'space':'cosine','batch_size':config.hnsw_batch_size,
                                   'sync_threshold':config.hnsw_sync_threshold,'num_threads':4}},
            metadata={'hnsw:space':'cosine','hnsw:batch_size':config.hnsw_batch_size,
                      'hnsw:sync_threshold':config.hnsw_sync_threshold,'embedding_model':config.embedding_model})
        try:
            self.collection.modify(configuration={'hnsw':{
                'batch_size':config.hnsw_batch_size,'sync_threshold':config.hnsw_sync_threshold,'num_threads':4}})
        except (AttributeError, TypeError, ValueError):
            # Older Chroma clients only accept these tuning values at creation.
            pass
        try:
            self.chroma_max_batch_size=self.client.get_max_batch_size()
        except (AttributeError, NotImplementedError):
            self.chroma_max_batch_size=5000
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

    def embed(self, texts, purpose='document', progress=None):
        from .embeddings import embed_cached

        def load(keys):
            cached = {}
            keys = list(keys)
            if not keys:
                return cached
            with self.db() as db:
                # Chunk the IN list below SQLite's parameter limit while doing
                # one manifest round trip per group instead of per vector.
                for start in range(0, len(keys), 900):
                    batch = keys[start:start + 900]
                    placeholders = ','.join('?' for _ in batch)
                    rows = db.execute(f'SELECT key,vector FROM embeddings WHERE key IN ({placeholders})', batch)
                    cached.update({key: json.loads(vector) for key, vector in rows})
            return cached

        def save(updates):
            with self.db() as db:
                db.executemany('INSERT OR REPLACE INTO embeddings VALUES(?,?)',
                               [(key, json.dumps(vector)) for key, vector in updates.items()])

        return embed_cached(self.config, self.revision, self.embedder, self.ollama, texts, load, save, purpose, progress)

    @staticmethod
    def _json(value):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'), default=str)

    def _save_ratebook_data(self, db, project, path, file_hash, data):
        db.execute('DELETE FROM ratebook_rows WHERE project=? AND path=?', (project, path))
        db.execute('DELETE FROM ratebook_tables WHERE project=? AND path=?', (project, path))
        db.execute('DELETE FROM ratebook_routines WHERE project=? AND path=?', (project, path))
        db.execute('DELETE FROM ratebook_books WHERE project=? AND path=?', (project, path))
        if not data:
            return
        db.execute('INSERT INTO ratebook_books VALUES(?,?,?,?)',
                   (project, path, file_hash, self._json(data.get('book', {}))))
        table_rows = []
        for table in data.get('tables', []):
            table = dict(table)
            rows = table.pop('rows', [])
            table_rows.append((project, path, table.get('code', ''), table.get('name', ''),
                               self._json(table), len(rows)))
            db.executemany('INSERT INTO ratebook_rows VALUES(?,?,?,?,?)',
                [(project, path, table.get('code', ''), index, self._json(values))
                 for index, values in enumerate(rows)])
        db.executemany('INSERT INTO ratebook_tables VALUES(?,?,?,?,?,?)', table_rows)
        db.executemany('INSERT INTO ratebook_routines VALUES(?,?,?,?,?)',
            [(project, path, item.get('code', ''), item.get('name', ''), self._json(item))
             for item in data.get('routines', [])])

    def replace_files_bulk(self, entries, chunking_seconds=0.0, progress=None):
        """Embed once, then add precomputed vectors in Chroma-sized batches."""
        entries = list(entries)
        if not entries:
            return {'chunks': 0, 'embedding_seconds': 0.0, 'chroma_add_seconds': 0.0}
        started = time.perf_counter()
        flat_chunks = [chunk for item in entries for chunk in item['chunks']]
        texts = [chunk.meta.get('preamble', '') + '\n' + chunk.text for chunk in flat_chunks]
        embedding_started = time.perf_counter()
        def embedding_progress(done, total):
            if progress:
                progress(done, total, f'Embedding chunks ({done}/{total})')
        vectors = self.embed(texts, progress=embedding_progress if progress else None) if texts else []
        embedding_seconds = time.perf_counter() - embedding_started
        if len(vectors) != len(flat_chunks):
            raise ValueError('Embedding/vector count mismatch before Chroma bulk add')

        old_ids = []
        with self.db() as db:
            for item in entries:
                old_ids.extend(row[0] for row in db.execute(
                    'SELECT id FROM chunks WHERE project=? AND path=?', (item['project'], item['path'])))

        batch_size = max(1, min(int(self.config.chroma_add_batch_size), int(self.chroma_max_batch_size)))
        chroma_started = time.perf_counter()
        for offset in range(0, len(flat_chunks), batch_size):
            batch = flat_chunks[offset:offset + batch_size]
            batch_vectors = vectors[offset:offset + batch_size]
            self.collection.add(ids=[chunk.id for chunk in batch],
                documents=[chunk.text for chunk in batch],
                metadatas=[{key: value for key, value in chunk.meta.items()
                            if isinstance(value, (str, int, float, bool))} for chunk in batch],
                embeddings=batch_vectors)
            if progress:
                progress(min(offset + len(batch), len(flat_chunks)), len(flat_chunks),
                         f'Adding vectors to Chroma ({min(offset + len(batch), len(flat_chunks))}/{len(flat_chunks)})')
        chroma_add_seconds = time.perf_counter() - chroma_started

        obsolete_ids = set(old_ids)
        with self.db() as db:
            for item in entries:
                project, path = item['project'], item['path']
                chunk_ids = [chunk.id for chunk in item['chunks']]
                obsolete_ids.difference_update(chunk_ids)
                db.execute('DELETE FROM chunks WHERE project=? AND path=?', (project, path))
                db.executemany('INSERT OR REPLACE INTO chunks VALUES(?,?,?,?,?)',
                    [(chunk.id, project, path, chunk.text, self._json(chunk.meta)) for chunk in item['chunks']])
                db.execute('''INSERT INTO files(project,path,hash,parser,mtime_ns,file_size,chunk_ids_json,
                    embedding_model,chunking_version) VALUES(?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(project,path) DO UPDATE SET hash=excluded.hash,parser=excluded.parser,
                    mtime_ns=excluded.mtime_ns,file_size=excluded.file_size,chunk_ids_json=excluded.chunk_ids_json,
                    embedding_model=excluded.embedding_model,chunking_version=excluded.chunking_version''',
                    (project, path, item['file_hash'], item['parser'], item.get('mtime_ns'), item.get('file_size'),
                     self._json(chunk_ids), self.config.embedding_model, VERSION))
                self._save_ratebook_data(db, project, path, item['file_hash'], item.get('ratebook_data'))
            db.execute("INSERT OR REPLACE INTO state VALUES('generation',?)", (str(time.time_ns()),))
        if obsolete_ids:
            self.collection.delete(ids=list(obsolete_ids))

        total_seconds = time.perf_counter() - started + chunking_seconds
        count = len(flat_chunks)
        rate = count / total_seconds if total_seconds else 0.0
        print(f'[rag-index] files={len(entries)} chunks={count} chunking={chunking_seconds:.2f}s '
              f'embedding={embedding_seconds:.2f}s chroma_add={chroma_add_seconds:.2f}s '
              f'total={total_seconds:.2f}s chunks_per_second={rate:.2f}')
        return {'chunks': count, 'embedding_seconds': embedding_seconds,
                'chroma_add_seconds': chroma_add_seconds, 'chunks_per_second': rate}

    def file_state(self):
        with self.db() as db:return {(p,f):(h,v) for p,f,h,v in db.execute('SELECT project,path,hash,parser FROM files')}

    def file_freshness(self):
        """Manifest hash/parser plus stat signature, used to skip unchanged file reads."""
        with self.db() as db:
            return {(p,path):(digest,parser,mtime_ns,file_size)
                    for p,path,digest,parser,mtime_ns,file_size in
                    db.execute('SELECT project,path,hash,parser,mtime_ns,file_size FROM files')}

    def touch_file(self,project,path,stat):
        """A file touched without content changes remains valid without re-embedding."""
        with self.db() as db:
            db.execute('UPDATE files SET mtime_ns=?,file_size=? WHERE project=? AND path=?',
                       (stat.st_mtime_ns,stat.st_size,project,path))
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

    def replace_file(self,project,path,file_hash,parser,chunks,mtime_ns=None,file_size=None):
        vectors=self.embed([c.meta.get('preamble','')+'\n'+c.text for c in chunks]) if chunks else []
        if chunks:
            mtime_ns=chunks[0].meta.get('mtime_ns',mtime_ns)
            file_size=chunks[0].meta.get('file_size',file_size)
        with self.vector_lock:
            with self.db() as db:
                old=[row[0] for row in db.execute('SELECT id FROM chunks WHERE project=? AND path=?',(project,path))]
            # Keep Chroma mutations serialized while embeddings run concurrently.
            for start in range(0,len(chunks),32):
                batch=chunks[start:start+32]
                self.collection.upsert(ids=[c.id for c in batch],documents=[c.text for c in batch],
                    metadatas=[{k:v for k,v in c.meta.items() if isinstance(v,(str,int,float,bool))} for c in batch],
                    embeddings=vectors[start:start+32])
            with self.db() as db:
                db.execute('DELETE FROM chunks WHERE project=? AND path=?',(project,path))
                db.executemany('INSERT OR REPLACE INTO chunks VALUES(?,?,?,?,?)',
                               [(c.id,project,path,c.text,json.dumps(c.meta)) for c in chunks])
                db.execute('''INSERT INTO files(project,path,hash,parser,mtime_ns,file_size) VALUES(?,?,?,?,?,?)
                           ON CONFLICT(project,path) DO UPDATE SET hash=excluded.hash,parser=excluded.parser,
                           mtime_ns=excluded.mtime_ns,file_size=excluded.file_size''',
                           (project,path,file_hash,parser,mtime_ns,file_size))
                db.execute("INSERT OR REPLACE INTO state VALUES('generation',?)",(str(time.time_ns()),))
            obsolete=list(set(old)-{c.id for c in chunks})
            if obsolete:self.collection.delete(ids=obsolete)

    def delete_file(self,project,path):
        with self.db() as db:
            ids=[r[0] for r in db.execute('SELECT id FROM chunks WHERE project=? AND path=?',(project,path))]
            db.execute('DELETE FROM chunks WHERE project=? AND path=?',(project,path))
            db.execute('DELETE FROM files WHERE project=? AND path=?',(project,path))
            db.execute('DELETE FROM ratebook_rows WHERE project=? AND path=?',(project,path))
            db.execute('DELETE FROM ratebook_tables WHERE project=? AND path=?',(project,path))
            db.execute('DELETE FROM ratebook_routines WHERE project=? AND path=?',(project,path))
            db.execute('DELETE FROM ratebook_books WHERE project=? AND path=?',(project,path))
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
