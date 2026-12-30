"""Local Rate Book Destination web application and idempotent receive API."""
import gzip
import hashlib
import io
import os
import sqlite3
import zlib
from collections import Counter
from contextlib import contextmanager
from html import escape
from itertools import islice
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Path as PathParam, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from lxml import etree
from pydantic import BaseModel, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import BASE, allowed_hosts, browser_url
from .parsers import tag
from .rating import export_members, exported_table_rows, ref, routine_steps, table_columns, value

app = FastAPI(title='Rate Book Destination', docs_url=None, redoc_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts())
MAX_COMPRESSED = 85 * 1024**2
MAX_DECOMPRESSED = 192 * 1024**2
BookKey = Annotated[str, PathParam(pattern=r'^[0-9a-f]{64}$')]


class BookExport(BaseModel):
    name: str
    edition: str
    jurisdiction: str
    product: str
    effective: str
    status: str
    project: str
    path: str
    public_id: str
    xml: str


@contextmanager
def storage():
    path = Path(os.environ.get('RATEBOOK_DESTINATION_DB', BASE / 'data' / 'ratebook-destination.sqlite3'))
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS books (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, edition TEXT NOT NULL,
                jurisdiction TEXT NOT NULL, product TEXT NOT NULL, effective TEXT NOT NULL,
                status TEXT NOT NULL, project TEXT NOT NULL, path TEXT NOT NULL,
                digest TEXT NOT NULL, payload BLOB NOT NULL, synced_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            yield db
    finally:
        db.close()


@app.get('/api/ratebooks')
def books():
    with storage() as db:
        return {'items':[dict(row) for row in db.execute("""SELECT id,name,edition,jurisdiction,product,
                   effective,status,project,path,synced_at FROM books ORDER BY name,edition,id""")]}


def save_export(book_id, body):
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
            data = stream.read(MAX_DECOMPRESSED + 1)
        if len(data) > MAX_DECOMPRESSED:
            raise HTTPException(413, 'Rate Book export is too large')
        packet = BookExport.model_validate_json(data)
    except (OSError, EOFError, zlib.error, ValidationError) as error:
        raise HTTPException(422, 'Invalid Rate Book export') from error
    digest = hashlib.sha256(data).hexdigest()
    with storage() as db:
        db.execute('BEGIN IMMEDIATE')
        existing = db.execute('SELECT digest FROM books WHERE id=?', (book_id,)).fetchone()
        if existing and existing['digest'] == digest:
            return {'id':book_id,'result':'unchanged'}
        db.execute("""INSERT INTO books(id,name,edition,jurisdiction,product,effective,status,project,path,digest,payload)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,
                   edition=excluded.edition,jurisdiction=excluded.jurisdiction,product=excluded.product,
                   effective=excluded.effective,status=excluded.status,project=excluded.project,
                   path=excluded.path,digest=excluded.digest,payload=excluded.payload,synced_at=CURRENT_TIMESTAMP""",
                   (book_id,packet.name,packet.edition,packet.jurisdiction,packet.product,packet.effective,
                    packet.status,packet.project,packet.path,digest,body))
        return {'id':book_id,'result':'updated' if existing else 'created'}


@app.put('/api/ratebooks/{book_id}')
async def receive(book_id: BookKey, request: Request):
    from starlette.concurrency import run_in_threadpool

    if request.headers.get('origin') or request.headers.get('content-type') != 'application/gzip':
        raise HTTPException(415, 'Use the source application to send a compressed Rate Book export')
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > MAX_COMPRESSED:
            raise HTTPException(413, 'Rate Book export is too large')
        body.extend(part)
    return await run_in_threadpool(save_export, book_id, bytes(body))


@app.delete('/api/ratebooks')
def unsync_all(request: Request):
    if request.headers.get('x-ratebook-action') != 'unsync-all':
        raise HTTPException(403, 'Use the destination dashboard to unsync all Rate Books')
    with storage() as db:
        removed = db.execute('DELETE FROM books').rowcount
    return {'removed': removed}


@app.delete('/api/ratebooks/{book_id}', status_code=204)
def unsync(book_id: BookKey, request: Request):
    if request.headers.get('x-ratebook-action') != 'unsync':
        raise HTTPException(403, 'Use the destination dashboard to unsync a Rate Book')
    with storage() as db:
        db.execute('DELETE FROM books WHERE id=?', (book_id,))
    return Response(status_code=204)


def received_export(book_id):
    with storage() as db:
        row = db.execute('SELECT payload FROM books WHERE id=?', (book_id,)).fetchone()
    if row is None:
        raise HTTPException(404, 'Rate Book not found')
    return BookExport.model_validate_json(gzip.decompress(row['payload']))


def inspect_export(book_id):
    packet = received_export(book_id)
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    try:
        root = etree.fromstring(packet.xml.encode('utf-8'), parser)
    except etree.XMLSyntaxError as error:
        raise HTTPException(422, 'The received XML could not be read') from error

    books = [node for node in root.iter() if tag(node) == 'RateBook' and len(node)]
    book = next((node for node in books if node.get('public-id') == packet.public_id), None)
    if book is None:
        if len(books) != 1:
            raise HTTPException(422, 'The received XML does not identify a single Rate Book')
        book = books[0]

    return packet, root, book


@app.get('/api/ratebooks/{book_id}/insights')
def insights(book_id: BookKey):
    packet, root, book = inspect_export(book_id)
    definitions = {}
    rows = Counter()
    for node in root.iter():
        label = tag(node)
        if label == 'RateTableDefinition' and len(node) and node.get('public-id'):
            definitions[node.get('public-id')] = node
        if label.endswith('RateFactorRow') and (table_id := ref(node, 'RateTable')):
            rows[table_id] += 1

    tables = []
    routines = []
    for index, node in enumerate(export_members(root, book, {'RateTable'})):
        definition_id = ref(node, 'Definition')
        definition = definitions.get(definition_id)
        table_id = node.get('public-id', '')
        tables.append({
            'index':index, 'line':node.sourceline,
            'name': value(node, 'TableCode') or value(definition, 'TableCode') or value(node, 'Name') or table_id,
            'rows': rows[table_id],
            'based_on': ref(node, 'BasedOnTable'),
            'definition_found': definition is not None,
            'missing_definition': bool(definition_id and definition is None),
        })
    names = Counter(table['name'].casefold() for table in tables if table['name'])
    for index, node in enumerate(export_members(root, book, {'CalcRoutineDefinition', 'RateRoutine'})):
        references = sorted({item.text.strip() for item in node.iter()
                             if tag(item) == 'TableCode' and item.text and item.text.strip()})
        routines.append({
            'index':index, 'line':node.sourceline,
            'name': value(node, 'Code') or value(node, 'Name') or node.get('public-id', ''),
            'tables': references,
            'unresolved_tables': [name for name in references if names[name.casefold()] != 1],
        })

    tables.sort(key=lambda item: (-item['rows'], item['name']))
    routines.sort(key=lambda item: item['name'])
    return {
        'book': packet.model_dump(exclude={'xml'}),
        'tables': tables,
        'routines': routines,
        'factor_rows': sum(table['rows'] for table in tables),
        'missing_definitions': sum(table['missing_definition'] for table in tables),
        'review': {
            'based_on':sum(bool(table['based_on']) for table in tables),
            'no_direct_rows':sum(table['rows'] == 0 for table in tables),
            'unresolved_references':sum(len(item['unresolved_tables']) for item in routines),
        },
    }


@app.get('/api/ratebooks/{book_id}/insights/{kind}/{index}')
def insight_detail(book_id: BookKey, kind: Literal['tables', 'routines'], index: Annotated[int, PathParam(ge=0)]):
    _, root, book = inspect_export(book_id)
    nodes = export_members(root, book, {'RateTable'} if kind == 'tables' else {'CalcRoutineDefinition', 'RateRoutine'})
    if index >= len(nodes):
        raise HTTPException(404, 'This item is no longer present in the received export')
    node = nodes[index]
    xml = etree.tostring(node, encoding='unicode', with_tail=False)
    if kind == 'routines':
        return {'xml':xml, 'line':node.sourceline, 'steps':routine_steps(node),
                'parameter_set':ref(node, 'ParameterSet') or ref(node, 'CalcRoutineParameterSet')}
    definition_id = ref(node, 'Definition')
    definition = next((item for item in root.iter() if definition_id
                       and tag(item) == 'RateTableDefinition' and item.get('public-id') == definition_id and len(item)), None)
    return {'xml':xml, 'line':node.sourceline,
            'columns':table_columns(definition),
            'rows':list(islice(exported_table_rows(root.iter(), node.get('public-id')), 25)),
            'definition_xml':etree.tostring(definition, encoding='unicode', with_tail=False) if definition is not None else ''}


@app.get('/api/ratebooks/{book_id}/xml')
def download(book_id: BookKey):
    packet = received_export(book_id)
    return Response(packet.xml, media_type='application/xml', headers={
        'Content-Disposition':f'attachment; filename="ratebook-{book_id[:12]}.xml"',
        'X-Content-Type-Options':'nosniff',
    })


@app.get('/style.css', include_in_schema=False)
def stylesheet():
    return FileResponse(Path(__file__).with_name('sync_ui') / 'style.css', media_type='text/css')


destination_ui = Path(__file__).with_name('destination_ui')


@app.api_route('/', methods=['GET', 'HEAD'], include_in_schema=False)
@app.api_route('/index.html', methods=['GET', 'HEAD'], include_in_schema=False)
def dashboard():
    sync_url = browser_url('GUIDEWIRE_SYNC_BROWSER_URL', 'http://127.0.0.1:8000/ratebook-sync/')
    html = (destination_ui / 'index.html').read_text(encoding='utf-8')
    return HTMLResponse(html.replace('{{SYNC_BROWSER_URL}}', escape(sync_url, quote=True)))


app.mount('/', StaticFiles(directory=destination_ui, html=True), name='destination')
