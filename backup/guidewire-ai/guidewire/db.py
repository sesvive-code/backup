"""Metadata, full-text search and durable ingestion state."""
import json
import sqlite3
import uuid
from contextlib import contextmanager
from filelock import FileLock

SKIP_EMBEDDING = "lower(f.path) LIKE '%/resources/systables/%' OR lower(f.path) LIKE '%/config/locale/%'"

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
 id INTEGER PRIMARY KEY, project TEXT NOT NULL, path TEXT NOT NULL, root TEXT NOT NULL,
 extension TEXT NOT NULL, size INTEGER NOT NULL, modified INTEGER NOT NULL, digest TEXT NOT NULL,
 parser TEXT NOT NULL, status TEXT NOT NULL, error TEXT, updated TEXT DEFAULT CURRENT_TIMESTAMP,
 UNIQUE(project,path)
);
CREATE TABLE IF NOT EXISTS index_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS file_hash ON files(digest);
CREATE TABLE IF NOT EXISTS facts (
 id INTEGER PRIMARY KEY, file_id INTEGER REFERENCES files(id) ON DELETE CASCADE,
 kind TEXT NOT NULL, name TEXT COLLATE NOCASE NOT NULL, parent TEXT NOT NULL,
 public_id TEXT NOT NULL, location TEXT NOT NULL, line INTEGER NOT NULL, attrs TEXT NOT NULL,
 jurisdiction TEXT COLLATE NOCASE NOT NULL, product TEXT COLLATE NOCASE NOT NULL,
 edition TEXT NOT NULL, effective TEXT NOT NULL, status TEXT COLLATE NOCASE NOT NULL
);
CREATE INDEX IF NOT EXISTS fact_name ON facts(kind,name);
CREATE INDEX IF NOT EXISTS fact_file ON facts(file_id,location);
CREATE INDEX IF NOT EXISTS fact_public ON facts(public_id);
CREATE TABLE IF NOT EXISTS refs (
 id INTEGER PRIMARY KEY, file_id INTEGER REFERENCES files(id) ON DELETE CASCADE,
 owner TEXT NOT NULL, target TEXT COLLATE NOCASE NOT NULL, kind TEXT NOT NULL,
 relation TEXT NOT NULL, location TEXT NOT NULL, line INTEGER
);
CREATE INDEX IF NOT EXISTS reference_target ON refs(target);
CREATE INDEX IF NOT EXISTS reference_owner ON refs(file_id,owner);
CREATE TABLE IF NOT EXISTS chunks (
 id INTEGER PRIMARY KEY AUTOINCREMENT, file_id INTEGER REFERENCES files(id) ON DELETE CASCADE,
 body TEXT NOT NULL, location TEXT NOT NULL, kind TEXT NOT NULL, symbol TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunk_file ON chunks(file_id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_search USING fts5(body,symbol,tokenize='unicode61');
CREATE TRIGGER IF NOT EXISTS chunk_insert AFTER INSERT ON chunks BEGIN
 INSERT INTO chunk_search(rowid,body,symbol) VALUES(new.id,new.body,new.symbol);
END;
CREATE TRIGGER IF NOT EXISTS chunk_delete AFTER DELETE ON chunks BEGIN
 DELETE FROM chunk_search WHERE rowid=old.id;
END;
CREATE TABLE IF NOT EXISTS vector_index (
 contract TEXT NOT NULL, chunk_id INTEGER REFERENCES chunks(id) ON DELETE CASCADE,
 PRIMARY KEY(contract,chunk_id)
);
CREATE TABLE IF NOT EXISTS vector_cache (
 contract TEXT NOT NULL, digest TEXT NOT NULL, embedding BLOB NOT NULL, PRIMARY KEY(contract,digest)
);
CREATE TABLE IF NOT EXISTS vector_deletions (
 contract TEXT NOT NULL, chunk_id INTEGER NOT NULL, PRIMARY KEY(contract,chunk_id)
);
CREATE TRIGGER IF NOT EXISTS vector_deleted BEFORE DELETE ON vector_index BEGIN
 INSERT OR IGNORE INTO vector_deletions VALUES(old.contract,old.chunk_id);
END;
CREATE TABLE IF NOT EXISTS jobs (
 id INTEGER PRIMARY KEY, state TEXT NOT NULL DEFAULT 'queued',
 retry INTEGER NOT NULL, structured_only INTEGER NOT NULL, stage TEXT NOT NULL DEFAULT 'queued',
 processed INTEGER NOT NULL DEFAULT 0, unchanged INTEGER NOT NULL DEFAULT 0,
 failures INTEGER NOT NULL DEFAULT 0, embedded INTEGER NOT NULL DEFAULT 0,
 message TEXT NOT NULL DEFAULT '', created TEXT DEFAULT CURRENT_TIMESTAMP,
 updated TEXT DEFAULT CURRENT_TIMESTAMP, source_signature TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_job ON jobs((1)) WHERE state IN ('queued','running');
CREATE TABLE IF NOT EXISTS vector_errors (
 contract TEXT NOT NULL, chunk_id INTEGER REFERENCES chunks(id) ON DELETE CASCADE,
 error TEXT NOT NULL, PRIMARY KEY(contract,chunk_id)
);
CREATE TABLE IF NOT EXISTS history (
 id INTEGER PRIMARY KEY, query TEXT NOT NULL, operation TEXT NOT NULL,
 created TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


@contextmanager
def connect(settings):
    settings.state.mkdir(parents=True, exist_ok=True)
    if settings.postgres_dsn:
        from .postgres_metadata import connect_postgres

        with connect_postgres(settings.postgres_dsn) as db:
            yield db
        return
    db = sqlite3.connect(settings.database, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA foreign_keys=ON')
        if db.execute('PRAGMA user_version').fetchone()[0] < 1:
            with FileLock(settings.state/'schema.lock',timeout=90):
                if db.execute('PRAGMA user_version').fetchone()[0] < 1:
                    db.execute('PRAGMA journal_mode=WAL')
                    db.executescript(SCHEMA + 'PRAGMA user_version=1;')
        with db:
            yield db
    finally:
        db.close()


def timestamp_sql(db):
    if getattr(db, 'is_postgres', False):
        return "to_char(statement_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')"
    return 'CURRENT_TIMESTAMP'


def scope_signature(settings):
    return json.dumps({key:str(value) for key,value in settings.sources.items()}, sort_keys=True)


def dataset_id(settings):
    with connect(settings) as db:
        existing = db.execute("SELECT value FROM index_state WHERE key='dataset'").fetchone()
        if not existing:
            db.execute("INSERT INTO index_state VALUES('dataset',?) ON CONFLICT DO NOTHING", (uuid.uuid4().hex,))
            existing = db.execute("SELECT value FROM index_state WHERE key='dataset'").fetchone()
        return existing[0]


def remember(db, query, operation):
    db.execute('INSERT INTO history(query,operation) VALUES(?,?)', (query, operation))
    db.execute('DELETE FROM history WHERE id <= (SELECT max(id)-500 FROM history)')


class ActiveJob(RuntimeError):
    pass


def queue(db, settings, structured_only, retry):
    row = db.execute("""INSERT INTO jobs(retry,structured_only,source_signature) VALUES(?,?,?)
                        ON CONFLICT DO NOTHING RETURNING id""",
                     (int(retry), int(structured_only), scope_signature(settings))).fetchone()
    if row is None:
        raise ActiveJob
    return row[0]


def status(db, settings):
    latest = db.execute('SELECT * FROM jobs ORDER BY id DESC LIMIT 1').fetchone()
    job = dict(latest) if latest else None
    if job:
        job.pop('source_signature')
    full = db.execute("SELECT * FROM jobs WHERE retry=0 AND source_signature=? ORDER BY id DESC LIMIT 1",
                      (scope_signature(settings),)).fetchone()
    files = dict(db.execute('SELECT status,count(*) FROM files GROUP BY status').fetchall())
    state=dict(db.execute("SELECT key,value FROM index_state WHERE key IN ('vector_model','vector_contract')"))
    contract=state.get('vector_contract') if state.get('vector_model','').casefold() == settings.ollama['embedding'].casefold() else None
    vectors = db.execute(f"""SELECT count(*) FROM vector_errors e
        JOIN chunks c ON c.id=e.chunk_id JOIN files f ON f.id=c.file_id
        WHERE e.contract=? AND NOT ({SKIP_EMBEDDING})""",(contract,)).fetchone()[0]
    embedded = db.execute('SELECT count(*) FROM vector_index WHERE contract=?',(contract,)).fetchone()[0]
    chunks = db.execute('SELECT count(*) FROM chunks').fetchone()[0]
    skipped = db.execute(f"""SELECT count(*) FROM files f JOIN chunks c ON c.file_id=f.id
        LEFT JOIN vector_index vi ON vi.contract=? AND vi.chunk_id=c.id
        WHERE ({SKIP_EMBEDDING}) AND vi.chunk_id IS NULL""", (contract,)).fetchone()[0]
    duplicates = db.execute("""SELECT coalesce(sum(n-1),0) FROM
                             (SELECT count(*) n FROM files WHERE status='parsed' GROUP BY digest HAVING count(*)>1) AS copies""").fetchone()[0]
    complete = bool(full and (full['state'] in {'completed','completed_with_errors'} or full['stage']=='embedding')
                    and not files.get('failed') and job['stage'] not in {'parsing','queued'}
                    and not full['message'].startswith('Missing roots:'))
    return {'job':job, 'files':files, 'vector_failures':vectors, 'embedded_chunks':embedded, 'duplicate_copies':duplicates,
            'chunks':chunks, 'embedding_target_chunks':chunks-skipped, 'keyword_only_chunks':skipped,
            'structured_scan_complete':complete,
            'scope':'Configured file types and folders in the last indexed local snapshot.'}


def put_file(db, project, path, root, file_stat, digest, revision, parsed, error):
    db.execute(f"""INSERT INTO files(project,path,root,extension,size,modified,digest,parser,status,error)
                  VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(project,path) DO UPDATE SET root=excluded.root,
                  size=excluded.size,modified=excluded.modified,digest=excluded.digest,parser=excluded.parser,
                  status=excluded.status,error=excluded.error,updated={timestamp_sql(db)}""",
               (project,path.as_posix(),str(root),path.suffix.lower(),file_stat.st_size,file_stat.st_mtime_ns,
                digest,revision,'failed' if error else 'parsed',error))
    file_id = db.execute('SELECT id FROM files WHERE project=? AND path=?', (project,path.as_posix())).fetchone()[0]
    for table in ('facts','refs','chunks'):
        db.execute(f'DELETE FROM {table} WHERE file_id=?', (file_id,))
    if parsed is None:
        return
    columns = ('kind','name','parent','public_id','location','line','attrs','jurisdiction','product','edition','effective','status')
    values = ((file_id, *(json.dumps(item[key],ensure_ascii=False) if key == 'attrs' else item.get(key,'')
                          for key in columns)) for item in parsed.facts)
    db.executemany('INSERT INTO facts(file_id,' + ','.join(columns) + ') VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', values)
    db.executemany('INSERT INTO refs(file_id,owner,target,kind,relation,location,line) VALUES(?,?,?,?,?,?,?)',
                   ((file_id,*row) for row in parsed.refs))
    chunks = set()
    for body, location, kind, symbol in parsed.chunks:
        identity = (body, location, symbol)
        if identity not in chunks:
            db.execute('INSERT INTO chunks(file_id,body,location,kind,symbol) VALUES(?,?,?,?,?)',
                       (file_id,body,location,kind,symbol))
            chunks.add(identity)
