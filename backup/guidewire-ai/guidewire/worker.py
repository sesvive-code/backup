"""Separate process for durable discovery, parsing, and embedding."""
import argparse
import logging
import os
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from pathlib import Path

from filelock import FileLock, Timeout

from .config import Settings
from .db import SKIP_EMBEDDING, connect, put_file, queue, scope_signature, timestamp_sql
from .models import Ollama
from .parsers import CODE, DOCS, IMAGES, SECRET, SKIP, XML, digest, parse

log = logging.getLogger(__name__)
REVISION = '2026.11.20-v1'
EXCLUDED_EXTENSIONS = ('.txt', '.wsdl')
EXTENSIONS = (CODE | DOCS | XML) - set(EXCLUDED_EXTENSIONS)


def allowed(path, settings):
    return (not path.is_symlink() and not SECRET.search(path.name) and not path.name.startswith(('~$', '.'))
            and path.suffix.lower() in (EXTENSIONS | IMAGES if settings.ocr else EXTENSIONS))


def discover(root, settings):
    def failed(error):
        raise error
    for folder, dirs, files in os.walk(root, onerror=failed, followlinks=False):
        directory = Path(folder)
        dirs[:] = sorted(name for name in dirs if name.casefold() not in SKIP and not name.startswith('.')
                         and not (directory / name).is_symlink()
                         and not (directory / name).is_junction())
        for name in sorted(files):
            path = directory / name
            if allowed(path, settings):
                yield path


def parse_file(path, old, settings, model):
    signature = f'{REVISION}:ocr={int(settings.ocr)}:{settings.ollama["ocr"] if settings.ocr else ""}'
    for attempt in range(3):
        original = None
        try:
            original = path.stat()
            version = signature + (':large-xml-v2' if path.suffix.lower() == '.xml' and original.st_size > 2_000_000 else '')
            if original.st_size > settings.max_file_bytes:
                raise ValueError('Source exceeds configured maximum file size')
            sha = digest(path)
            if old and old['status'] == 'parsed' and old['digest'] == sha and old['parser'] == version:
                return original, sha, version, None, None, True
            parsed = parse(path, model.recognize if settings.ocr else None)
            final = path.stat()
            if (original.st_size,original.st_mtime_ns) != (final.st_size,final.st_mtime_ns):
                raise OSError('Source changed while parsing')
            return final, sha, version, parsed, None, False
        except OSError as error:
            if attempt < 2:
                log.warning('Parse retry path=%s attempt=%s error=%s', path.name, attempt + 1, type(error).__name__)
                time.sleep(0.25 * 2**attempt)
                continue
            return original, '', signature, None, f'{type(error).__name__}: source read failed', False
        except Exception as error:
            message = f'{type(error).__name__}: {error}'
            return original, '', signature, None, message.replace(str(path), path.name)[:400], False
    raise AssertionError('Unreachable')


def parse_sources(db, settings, model, job, stop):
    missing = []
    db.execute('CREATE TEMP TABLE reparsed(file_id BIGINT PRIMARY KEY)')
    for project, root in settings.sources.items():
        if stop.is_set():
            break
        if not root.is_dir():
            missing.append(project)
            continue
        temp_schema = 'pg_temp' if getattr(db, 'is_postgres', False) else 'temp'
        db.execute(f'DROP TABLE IF EXISTS {temp_schema}.seen')
        db.execute('CREATE TEMP TABLE seen(path TEXT PRIMARY KEY)')
        if job['retry']:
            source = (root / row[0] for row in db.execute(
                "SELECT path FROM files WHERE project=? AND status='failed'", (project,)).fetchall())
        else:
            source = discover(root, settings)
        with ThreadPoolExecutor(max_workers=settings.workers) as pool:
            while not stop.is_set() and (batch := list(islice(source,settings.file_batch))):
                work = []
                for path in batch:
                    relative = path.relative_to(root)
                    old = db.execute('SELECT * FROM files WHERE project=? AND path=? AND root=?',
                                     (project,relative.as_posix(),str(root))).fetchone()
                    work.append((relative,pool.submit(parse_file,path,old,settings,model)))
                results = [(relative,future.result()) for relative,future in work]
                with db:
                    for relative, (info, sha, revision, parsed, error, unchanged) in results:
                        db.execute('INSERT INTO seen VALUES(?)', (relative.as_posix(),))
                        if not unchanged and info is not None:
                            put_file(db, project, relative, root, info, sha, revision, parsed, error)
                            if job['retry'] and not error:
                                db.execute('INSERT INTO reparsed SELECT id FROM files WHERE project=? AND path=? ON CONFLICT DO NOTHING',
                                           (project,relative.as_posix()))
                        elif info is None:
                            db.execute('DELETE FROM files WHERE project=? AND path=?', (project,relative.as_posix()))
                        else:
                            db.execute('UPDATE files SET modified=?,size=? WHERE project=? AND path=? AND modified<>?',
                                       (info.st_mtime_ns,info.st_size,project,relative.as_posix(),info.st_mtime_ns))
                        if error:
                            log.warning('Parse failed project=%s path=%s error=%s', project, relative, error)
                        db.execute(f'''UPDATE jobs SET processed=processed+1,unchanged=unchanged+?,failures=failures+?,
                                      message=?,updated={timestamp_sql(db)} WHERE id=?''',
                                   (int(unchanged),int(bool(error)),f'Parsing {project}/{relative.as_posix()}',job['id']))
        if not stop.is_set() and not job['retry']:
            with db:
                db.execute('DELETE FROM files WHERE project=? AND path NOT IN (SELECT path FROM seen)', (project,))
    return missing


def embed_sources(db, settings, models, job, stop):
    from .vectors import Vectors
    index = Vectors(settings, models)
    with db:
        index.activate(db)
        db.execute(f"UPDATE jobs SET stage='embedding',message='',updated={timestamp_sql(db)} WHERE id=?", (job['id'],))
    while not stop.is_set():
        with db:
            if not index.remove_obsolete(db):
                break
    priority = "f.extension IN ('.gs','.gsx','.pcf')"
    geodata = "lower(f.path) LIKE '%/geodata/%'"
    core = "c.kind='ratebook' OR f.project='documents'"
    for scope in (
        f'NOT ({geodata}) AND ({priority} OR {core})',
        f'NOT ({geodata}) AND NOT ({priority} OR {core})',
        geodata,
    ):
        if stop.is_set():
            return
        embed_scope(db,settings,index,job,stop,scope)


def embed_scope(db,settings,index,job,stop,scope):
    cursor = 0
    while not stop.is_set():
        rows = db.execute(f'''SELECT c.*,f.project,f.extension,f.path FROM chunks c JOIN files f ON f.id=c.file_id
            LEFT JOIN vector_index vi ON vi.chunk_id=c.id AND vi.contract=?
            LEFT JOIN vector_errors ve ON ve.chunk_id=c.id AND ve.contract=?
            WHERE c.id>? AND vi.chunk_id IS NULL AND (?=0 OR ve.chunk_id IS NOT NULL
               OR c.file_id IN (SELECT file_id FROM reparsed))
            AND NOT ({SKIP_EMBEDDING}) AND ({scope})
            ORDER BY c.id LIMIT ?''', (index.contract,index.contract,cursor,job['retry'],settings.ollama['embed_batch'])).fetchall()
        if not rows:
            break
        cursor = rows[-1]['id']
        def add(batch):
            with db:
                index.add(db, batch)
                db.execute(f'''UPDATE jobs SET embedded=embedded+?,message=?,updated={timestamp_sql(db)} WHERE id=?''',
                           (len(batch),f"Embedding {batch[-1]['project']}/{batch[-1]['path']}",job['id']))
        try:
            add(rows)
        except Exception:
            for row in rows:
                if stop.is_set():
                    return
                try:
                    add([row])
                except Exception as error:
                    log.warning('Embedding failed project=%s path=%s type=%s',row['project'],row['path'],type(error).__name__)
                    with db:
                        db.execute('INSERT INTO vector_errors VALUES(?,?,?) ON CONFLICT(contract,chunk_id) DO UPDATE SET error=excluded.error',
                                   (index.contract,row['id'],type(error).__name__))
        # Give interactive clients a chance to acquire the shared model slot.
        stop.wait(0.05)


def execute(settings, job, stop):
    if job['source_signature'] != scope_signature(settings):
        raise ValueError('Worker source configuration differs from the queued job')
    model = Ollama(settings)
    try:
        with connect(settings) as db:
            with db:
                if not getattr(db, 'is_postgres', False):
                    # SQLite cascades look up children by chunk_id, the second key column.
                    db.execute('CREATE INDEX IF NOT EXISTS vector_index_chunk ON vector_index(chunk_id)')
                    db.execute('CREATE INDEX IF NOT EXISTS vector_errors_chunk ON vector_errors(chunk_id)')
                db.execute('DELETE FROM files WHERE lower(extension) IN (?,?)', EXCLUDED_EXTENSIONS)
            resuming_vectors = job['stage']=='embedding' and not job['retry']
            if resuming_vectors:
                db.execute('CREATE TEMP TABLE reparsed(file_id BIGINT PRIMARY KEY)')
                missing = [name for name,root in settings.sources.items() if not root.is_dir()]
                with db:
                    db.execute(f"UPDATE jobs SET state='running',updated={timestamp_sql(db)} WHERE id=?", (job['id'],))
            else:
                with db:
                    db.execute(f"""UPDATE jobs SET state='running',stage='parsing',processed=0,unchanged=0,failures=0,
                                  embedded=0,updated={timestamp_sql(db)} WHERE id=?""", (job['id'],))
                missing = parse_sources(db,settings,model,job,stop)
            if not stop.is_set() and not job['structured_only']:
                embed_sources(db,settings,model,job,stop)
            if not stop.is_set():
                errors = db.execute("SELECT EXISTS(SELECT 1 FROM files WHERE status='failed')").fetchone()[0]
                vector_errors = db.execute(f"""SELECT EXISTS(SELECT 1 FROM vector_errors e
                    JOIN chunks c ON c.id=e.chunk_id JOIN files f ON f.id=c.file_id
                    WHERE NOT ({SKIP_EMBEDDING}))""").fetchone()[0]
                with db:
                    db.execute(f"UPDATE jobs SET state=?,stage='finished',message=?,updated={timestamp_sql(db)} WHERE id=?",
                               ('completed_with_errors' if missing or errors or vector_errors else 'completed',
                                'Missing roots: ' + ', '.join(missing) if missing else '',job['id']))
    finally:
        model.close()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--once', action='store_true')
    cli.add_argument('--queue', action='store_true')
    cli.add_argument('--structured-only', action='store_true')
    cli.add_argument('--retry-failed', action='store_true')
    options=cli.parse_args()
    logging.basicConfig(level=logging.INFO)
    settings=Settings.load()
    settings.state.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    lock = FileLock(settings.state / 'worker.lock',timeout=0)
    try:
        lock.acquire()
    except Timeout:
        cli.exit(1, 'Another ingestion worker holds the lock for this index. Check the Ingestion dashboard.\n')
    try:
        if options.queue:
            with connect(settings) as db:
                present=db.execute("SELECT id FROM jobs WHERE state IN ('queued','running')").fetchone()
                if present is None:
                    print('Queued job', queue(db,settings,options.structured_only,options.retry_failed), flush=True)
        while not stop.is_set():
            with connect(settings) as db:
                job=db.execute("SELECT * FROM jobs WHERE state IN ('queued','running')").fetchone()
            if job:
                try:
                    execute(settings,job,stop)
                except Exception as error:
                    log.exception('Job %s failed',job['id'])
                    with connect(settings) as db:
                        db.execute(f"UPDATE jobs SET state='failed',message=?,updated={timestamp_sql(db)} WHERE id=?",
                                   (f'{type(error).__name__}: see worker log',job['id']))
                    if options.once:
                        raise
            if options.once:
                break
            stop.wait(2)
    finally:
        lock.release()


if __name__=='__main__':
    main()
