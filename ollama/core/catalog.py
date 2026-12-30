"""Persistent metadata catalog and bounded lazy XML loading for large libraries."""
from collections import OrderedDict
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET

from core.ask_ratebook import RatebookError, RatebookStore, parse_ratebook_file, _find_ci
from project_paths import DATA_DIR

SORTS = {'name': 'name COLLATE NOCASE, code, edition', 'effective_desc': 'effective DESC, code, edition',
         'edition_desc': 'edition DESC, code', 'tables_desc': 'table_count DESC, code',
         'routines_desc': 'routine_count DESC, code'}
class BookNotFound(RatebookError):
    pass


VALID = 'book_id IN (SELECT book_id FROM files GROUP BY book_id HAVING count(*)=1)'


def identity(code, edition):
    return hashlib.sha256(f'{code}\0{edition}'.encode()).hexdigest()[:24]


def metadata(path, synthetic=False):
    """Stream scalar headers/counts without retaining every table row in memory."""
    values, stack = {}, []
    tables = rows = routines = 0
    found = False
    for event, node in ET.iterparse(path, events=('start', 'end')):
        tag = node.tag.rsplit('}', 1)[-1] if isinstance(node.tag, str) else ''
        if event == 'start':
            stack.append(tag)
            continue
        if tag == 'RateBook':
            found = True
        if len(stack) >= 2 and stack[-2] == 'RateBook' and tag in {'BookCode','BookName','BookDesc','BookEdition','Status','EffectiveDate','DemoData'}:
            values[tag] = (node.text or '').strip()
        if tag == 'RateTable' and len(stack) >= 2 and stack[-2] == 'RateTables':
            tables += 1
        if tag.endswith('RateFactorRow'):
            rows += 1
        if tag == 'CalcRoutineDefinition' and len(stack) == 2:
            routines += 1
        stack.pop()
        node.clear()
    if not found:
        raise RatebookError('No RateBook element')
    code = values.get('BookCode') or path.stem
    try:
        edition = int(values.get('BookEdition', '1'))
    except ValueError:
        raise RatebookError('Invalid BookEdition') from None
    return {'book_id': identity(code, edition), 'code': code,
            'name': values.get('BookName') or values.get('BookDesc') or path.stem,
            'edition': edition, 'status': values.get('Status') or 'Unknown',
            'effective': values.get('EffectiveDate', '')[:10], 'source_file': path.name,
            'table_count': tables, 'row_count': rows, 'routine_count': routines, 'synthetic': synthetic or values.get('DemoData','').casefold()=='true'}


class Catalog:
    def __init__(self, directory, dataset='local', cache_path=None):
        self.directory = Path(directory).resolve()
        self.dataset = dataset
        key = hashlib.sha256(str(self.directory).encode()).hexdigest()[:16]
        self.path = Path(cache_path) if cache_path else DATA_DIR / 'indexes' / 'catalog' / f'{dataset}-{key}.sqlite3'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.checked = -float('inf')
        self.loaded = OrderedDict()
        self.summary_cache = None
        self._initialize()

    def _initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS files (
                    path TEXT PRIMARY KEY, mtime_ns INTEGER, size INTEGER,
                    book_id TEXT, code TEXT, name TEXT, edition INTEGER, status TEXT,
                    effective TEXT, table_count INTEGER, row_count INTEGER, routine_count INTEGER, data TEXT
                );
                CREATE INDEX IF NOT EXISTS catalog_identity ON files(book_id);
                CREATE INDEX IF NOT EXISTS catalog_status ON files(status);
                CREATE TABLE IF NOT EXISTS errors(path TEXT PRIMARY KEY, mtime_ns INTEGER, size INTEGER, message TEXT);
                CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY,value INTEGER);
                INSERT OR IGNORE INTO state VALUES('generation',0);
            ''')

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def refresh(self, force=False):
        with self.lock:
            if not self.path.is_file():
                self._initialize()
                self.summary_cache = None
                self.checked = -float('inf')
            if not force and time.monotonic() - self.checked < 2:
                return
            if not self.directory.is_dir():
                raise RatebookError(f'Catalog directory unavailable: {self.directory}')
            with self.db() as db:
                states = {r['path']: (r['mtime_ns'], r['size']) for r in db.execute('SELECT path,mtime_ns,size FROM files UNION ALL SELECT path,mtime_ns,size FROM errors')}
                current = {}
                changed = False
                for path in sorted(self.directory.glob('*.xml')):
                    if path.is_symlink():
                        continue
                    try:
                        stat = path.stat()
                    except FileNotFoundError:
                        continue
                    signature = (stat.st_mtime_ns, stat.st_size)
                    current[path.name] = signature
                    if states.get(path.name) == signature:
                        continue
                    changed = True
                    db.execute('DELETE FROM files WHERE path=?', (path.name,))
                    db.execute('DELETE FROM errors WHERE path=?', (path.name,))
                    try:
                        record = metadata(path, self.dataset == 'demo')
                        after = path.stat()
                        if (after.st_mtime_ns, after.st_size) != signature:
                            raise RatebookError('File changed during catalog update; retry')
                        db.execute('INSERT INTO files VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                                   (path.name, *signature, record['book_id'], record['code'], record['name'], record['edition'], record['status'],
                                    record['effective'], record['table_count'], record['row_count'], record['routine_count'], json.dumps(record)))
                    except (OSError, ET.ParseError, RatebookError) as exc:
                        db.execute('INSERT INTO errors VALUES(?,?,?,?)', (path.name, *signature, f'{path.name}: {exc}'))
                for name in states.keys() - current.keys():
                    changed = True
                    db.execute('DELETE FROM files WHERE path=?', (name,))
                    db.execute('DELETE FROM errors WHERE path=?', (name,))
                if changed:
                    db.execute("UPDATE state SET value=value+1 WHERE key='generation'")
                    self.summary_cache = None
                self.checked = time.monotonic()

    def generation(self):
        with self.db() as db:
            return str(db.execute("SELECT value FROM state WHERE key='generation'").fetchone()[0])

    def warnings(self):
        with self.db() as db:
            messages = [r[0] for r in db.execute('SELECT message FROM errors ORDER BY path')]
            messages += [f"Duplicate book code/edition excluded: {r[0]} edition {r[1]}" for r in
                         db.execute('SELECT code,edition FROM files GROUP BY book_id HAVING count(*)>1')]
            return messages

    def summary(self):
        generation = self.generation()
        with self.lock:
            if self.summary_cache and self.summary_cache[0] == generation:
                return self.summary_cache[1]
            with self.db() as db:
                row = db.execute(f'''SELECT count(*) total_books,count(DISTINCT code) families,
                    coalesce(sum(table_count),0) tables,coalesce(sum(row_count),0) rows,
                    coalesce(sum(routine_count),0) routines,min(effective) effective_from,max(effective) effective_to
                    FROM files WHERE {VALID}''').fetchone()
                result = dict(row)
                result['effective_from'] = result['effective_from'] or ''
                result['effective_to'] = result['effective_to'] or ''
                result['statuses'] = [dict(r) for r in db.execute(f'SELECT status,count(*) count FROM files WHERE {VALID} GROUP BY status ORDER BY count DESC,status')]
                result['top_books'] = [json.loads(r[0]) for r in db.execute(f'SELECT data FROM files WHERE {VALID} ORDER BY table_count DESC,code LIMIT 8')]
                self.summary_cache = (generation, result)
                return result

    def default(self):
        with self.db() as db:
            row = db.execute(f"SELECT data FROM files WHERE {VALID} ORDER BY (lower(status)='active') DESC,edition DESC,code LIMIT 1").fetchone()
            return json.loads(row[0]) if row else None

    def query(self, q='', status='', page=1, page_size=10, sort='name'):
        self.refresh()
        if sort not in SORTS:
            raise ValueError('Unsupported catalog sort')
        if not 1 <= page_size <= 100 or page < 1:
            raise ValueError('Invalid catalog pagination')
        conditions, args = [VALID], []
        if q.strip():
            escaped = q.strip().replace('!', '!!').replace('%', '!%').replace('_', '!_')
            conditions.append("(name LIKE ? ESCAPE '!' OR code LIKE ? ESCAPE '!' OR path LIKE ? ESCAPE '!')")
            args.extend(['%' + escaped + '%'] * 3)
        if status:
            conditions.append('lower(status)=lower(?)')
            args.append(status)
        where = ' AND '.join(conditions)
        with self.db() as db:
            total = db.execute(f'SELECT count(*) FROM files WHERE {where}', args).fetchone()[0]
            pages = max(1, (total + page_size - 1) // page_size)
            page = min(page, pages)
            rows = db.execute(f'SELECT data FROM files WHERE {where} ORDER BY {SORTS[sort]} LIMIT ? OFFSET ?',
                              [*args, page_size, (page - 1) * page_size]).fetchall()
        default = self.default()
        return {'dataset': self.dataset, 'synthetic': self.dataset == 'demo', 'total': total, 'page': page,
                'page_size': page_size, 'pages': pages, 'books': [json.loads(r[0]) for r in rows],
                'summary': self.summary(), 'default_book_id': default['book_id'] if default else '',
                'default_edition': default['edition'] if default else 0, 'warnings': self.warnings(),
                'generation': self.generation()}

    def record(self, book_id):
        self.refresh()
        with self.db() as db:
            row = db.execute(f'SELECT data FROM files WHERE book_id=? AND {VALID}', (book_id,)).fetchone()
        if not row:
            raise BookNotFound('Book not found in the selected catalog')
        return json.loads(row[0])

    def load(self, record):
        path = self.directory / record['source_file']
        stat = path.stat()
        key = (record['book_id'], stat.st_mtime_ns, stat.st_size)
        with self.lock:
            if key not in self.loaded:
                parsed = parse_ratebook_file(path)
                if parsed.book_id != record['book_id']:
                    self.checked = -float('inf')
                    raise RatebookError('Book identity changed on disk; reload the catalog')
                self.loaded[key] = parsed
                while len(self.loaded) > 32:
                    self.loaded.popitem(last=False)
            self.loaded.move_to_end(key)
            return self.loaded[key]

    def selected_store(self, book_id=None):
        self.refresh()
        record = self.record(book_id) if book_id else self.default()
        if record is None:
            raise RatebookError('No usable books in the selected catalog')
        with self.db() as db:
            relatives = [json.loads(r[0]) for r in db.execute(f'SELECT data FROM files WHERE code=? AND edition<=? AND {VALID} ORDER BY edition',
                                                            (record['code'], record['edition']))]
        chosen = self.load(record)
        return CatalogSelection(self, chosen, relatives), chosen


class CatalogSelection(RatebookStore):
    """One selected book; load ancestors only if a requested table needs them."""
    def __init__(self, catalog, chosen, relatives):
        self.catalog = catalog
        self.directory = catalog.directory
        self.books = [chosen]
        self.errors = catalog.warnings()
        self.ancestors = [item for item in reversed(relatives) if item['edition'] < chosen.edition]

    def default_book(self):
        return self.books[0]

    def resolve_table(self, code, edition=None):
        book = self.get_book(edition)
        table = _find_ci(book.tables, code)
        if table is None:
            raise RatebookError(f'Table {code!r} not found in selected book')
        if table.rows:
            return table, book, False
        for record in self.ancestors:
            source = self.catalog.load(record)
            inherited = _find_ci(source.tables, table.code)
            if inherited and inherited.rows:
                return inherited, source, True
        return table, book, False
