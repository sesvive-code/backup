"""Categorized uploads with durable indexing state and explicit retry."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from itertools import islice
import logging
import os
import shutil
from pathlib import Path
import re
import sqlite3
import threading
import uuid
import zipfile

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from project_paths import DATA_DIR
from rag.access import EXTENSIONS, SECRET_NAME, SECRET_VALUE, permitted, safe_source
from rag.chunking import chunk_file, VERSION
from rag.config import load_config
from rag.ingestion import writer_lock

router = APIRouter(prefix='/api/uploads', tags=['Knowledge uploads'])
logger = logging.getLogger(__name__)
CATEGORIES = {'ratebooks':'Ratebooks','rating_docs':'Ratebook documents','rating_code':'Rating code','general':'General knowledge'}
MAX_UPLOAD = 20_000_000
# Existing parser contracts support these types; archives/executables/legacy Office
# formats are not treated as readable documents.
SUPPORTED = set(EXTENSIONS)
_executor = None
_executor_lock = threading.Lock()


def registry_path():
    return DATA_DIR / 'indexes' / 'uploads.sqlite3'


@contextmanager
def registry():
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        db.execute('''CREATE TABLE IF NOT EXISTS uploads (
            id TEXT PRIMARY KEY, category TEXT NOT NULL, filename TEXT NOT NULL,
            path TEXT NOT NULL, root TEXT NOT NULL, staging TEXT NOT NULL,
            digest TEXT NOT NULL, status TEXT NOT NULL, chunks INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
            UNIQUE(category,digest))''')
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def public(row):
    return {key:row[key] for key in ('id','category','filename','path','status','chunks','error','created_at')}



def current_upload_records(rows):
    records=[public(row) for row in rows]
    pending=[record for record in records if record['status']=='indexed']
    if not pending:return records
    try:
        from rag.service import get_service
        service=get_service()
        with service.store.db() as connection:
            for record in pending:
                if service.config.backend=='local':
                    values=connection.execute('SELECT metadata FROM chunks WHERE project=? AND path=?',(record['category'],record['path'])).fetchall()
                    metadata=[json.loads(value[0]) for value in values]
                else:
                    connection.execute('SELECT metadata FROM chunks WHERE project=%s AND path=%s',(record['category'],record['path']))
                    metadata=[value[0] for value in connection.fetchall()]
                fresh=sum(safe_source(meta,service.config.projects) for meta in metadata)
                record['chunks']=fresh
                if not fresh:
                    record['status']='failed'
                    record['error']=('Source changed or is missing. Refresh changed files or upload the corrected source.' if metadata else
                        'This file is not in the current RAG index. Retry indexing or rebuild RAG.')
    except Exception:
        for record in pending:
            record['status']='failed'
            record['error']='Current index status is unavailable. Check RAG index management and refresh status.'
    return records


def update(identifier, **values):
    with registry() as db:
        db.execute('UPDATE uploads SET '+','.join(f'{key}=?' for key in values)+' WHERE id=?', (*values.values(),identifier))


def validate_archive(path):
    if path.suffix.lower() not in {'.docx','.pptx','.xlsx'}:
        return
    with zipfile.ZipFile(path) as archive:
        info = archive.infolist()
        if len(info)>3000 or sum(item.file_size for item in info)>100_000_000:
            raise ValueError('Office document expands beyond processing limits.')
        if any(item.flag_bits & 1 for item in info):
            raise ValueError('Password-protected Office documents are unsupported.')


def process_upload(identifier):
    try:
        from rag.service import get_service
        service = get_service()
        with writer_lock(service.store):
            # A rebuild may switch directories while this worker waits for the
            # prior writer lock. Requeue before claiming the upload in that case.
            if get_service().store is not service.store:
                enqueue(identifier)
                return
            with registry() as db:
                row = db.execute('SELECT * FROM uploads WHERE id=?',(identifier,)).fetchone()
                if not row or row['status']!='queued':
                    return
                db.execute("UPDATE uploads SET status='indexing',error='' WHERE id=?",(identifier,))
            config = service.config
            root = Path(config.projects.get(row['category'], ''))
            if row['category'] not in config.projects or str(root.resolve())!=row['root']:
                raise ValueError('Category location changed. Restore its configuration before retrying.')
            target = root / row['path']
            staged = Path(row['staging'])
            source = staged if staged.exists() else target
            if not source.is_file() or source.is_symlink():
                raise ValueError('Saved upload is unavailable. Upload the file again.')
            if hashlib.sha256(source.read_bytes()).hexdigest()!=row['digest']:
                raise ValueError('Saved upload changed. Upload the revised file again.')
            validate_archive(source)
            if row['category']=='ratebooks' and source.suffix.lower()=='.xml':
                from core.ask_ratebook import parse_ratebook_file
                parse_ratebook_file(source)
            chunks = list(islice(chunk_file(source,row['category'],source.parent,config.max_chunk_tokens),20001))
            if not chunks:
                raise ValueError('No readable text found. Scanned PDFs need OCR; empty documents cannot be indexed.')
            if len(chunks)>20000:
                raise ValueError('Document exceeds the extracted chunk limit. Split it into smaller documents.')
            if any(SECRET_VALUE.search(chunk.text) for chunk in chunks):
                if staged.exists():
                    staged.unlink()
                raise ValueError('Possible credentials detected. Remove secret values and upload a corrected file.')
            root.mkdir(parents=True,exist_ok=True)
            if not permitted(source,source.parent):
                raise ValueError('This file is excluded by the source access policy.')
            if staged.exists():
                # Exclusive creation prevents overwriting any existing source.
                temporary = root / ('.upload-'+identifier+'.tmp')
                try:
                    with temporary.open('xb') as destination, staged.open('rb') as stream:
                        shutil.copyfileobj(stream,destination,1024*1024)
                    os.link(temporary,target)
                finally:
                    temporary.unlink(missing_ok=True)
                staged.unlink()
            stat = target.stat()
            for chunk in chunks:
                chunk.meta.update(path=row['path'],source_root=str(root.resolve()),
                    file_hash=row['digest'],mtime_ns=stat.st_mtime_ns,file_size=stat.st_size)
                chunk.finish()
            contract = VERSION+':'+hashlib.sha256(f'{root.resolve()}:{config.max_chunk_tokens}'.encode()).hexdigest()[:16]
            service.store.replace_file(row['category'],row['path'],row['digest'],contract,chunks)
            update(identifier,status='indexed',chunks=len(chunks),error='')
    except Exception as exc:
        logger.warning('Upload indexing failed id=%s type=%s',identifier,type(exc).__name__,exc_info=True)
        # Parser errors can include content; only our intentional validation
        # errors are public. Provider/driver/parser details remain in server logs.
        safe = str(exc) if type(exc) is ValueError and str(exc).startswith((
            'Office document','Password-protected','Category location','Saved upload',
            'No readable text','Document exceeds','Possible credentials','This file')) else \
            'Indexing failed. Check the document format and local embedding service, then retry.'
        update(identifier,status='failed',error=safe)


def enqueue(identifier):
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=1,thread_name_prefix='upload-index')
        _executor.submit(process_upload,identifier)


def resume_uploads():
    """Recovery happens under the same writer lock used by all upload workers."""
    with registry() as db:
        pending = db.execute("SELECT id FROM uploads WHERE status IN ('queued','indexing')").fetchall()
    if not pending:
        return
    try:
        from rag.service import get_service
        with writer_lock(get_service().store):
            with registry() as db:
                db.execute("UPDATE uploads SET status='queued' WHERE status='indexing'")
                identifiers = [r['id'] for r in db.execute("SELECT id FROM uploads WHERE status='queued'")]
        for identifier in identifiers:
            enqueue(identifier)
    except Exception:
        logger.warning('Upload recovery unavailable',exc_info=True)
        for row in pending:
            update(row['id'],status='failed',error='Index initialization unavailable. Check the embedding service and retry indexing.')


def close_uploads():
    global _executor
    with _executor_lock:
        executor,_executor = _executor,None
    if executor:
        executor.shutdown(wait=True)


@router.get('')
def list_uploads(category: str = '', page: int = Query(1,ge=1), page_size: int = Query(20,ge=1,le=50)):
    if category and category not in CATEGORIES:
        raise ValueError('Choose an upload category.')
    config = load_config()
    where,params = (' WHERE category=?',(category,)) if category else ('',())
    with registry() as db:
        total = db.execute('SELECT count(*) FROM uploads'+where,params).fetchone()[0]
        pages = max(1,(total+page_size-1)//page_size)
        page = min(page,pages)
        rows = db.execute('SELECT * FROM uploads'+where+' ORDER BY created_at DESC LIMIT ? OFFSET ?',(*params,page_size,(page-1)*page_size)).fetchall()
    return {'categories':[{'id':key,'label':label,'available':key in config.projects} for key,label in CATEGORIES.items()],
            'extensions':sorted(SUPPORTED),'max_file_bytes':min(MAX_UPLOAD,config.max_file_bytes),
            'uploads':current_upload_records(rows),'total':total,'page':page,'pages':pages,'page_size':page_size}


@router.post('',status_code=202)
async def upload_document(category: str = Form(...), file: UploadFile = File(...)):
    config = load_config()
    if category not in CATEGORIES or category not in config.projects:
        raise ValueError('Choose an available upload category.')
    name = file.filename or ''
    if not name or len(name)>180 or name!=Path(name).name or re.search(r'[\\/\x00-\x1f\x7f]',name):
        raise ValueError('Use a filename without directory paths or control characters (maximum 180 characters).')
    if Path(name).suffix.lower() not in SUPPORTED or SECRET_NAME.search(name) or name.startswith(('.', '~$')):
        raise ValueError('Unsupported or excluded filename. Choose a supported document or code file without secrets.')
    identifier = uuid.uuid4().hex
    # Normalize stored extension while retaining the original display filename.
    stem = Path(name).stem.encode('utf-8')[:180].decode('utf-8',errors='ignore')
    stored = identifier+'_'+stem+Path(name).suffix.lower()
    stage = DATA_DIR / 'uploads' / 'staging' / stored
    stage.parent.mkdir(parents=True,exist_ok=True)
    digest,size = hashlib.sha256(),0
    persisted = False
    try:
        with stage.open('xb') as stream:
            while block := await file.read(1024*1024):
                size += len(block)
                if size>min(MAX_UPLOAD,config.max_file_bytes):
                    raise HTTPException(413,'File exceeds the upload size limit.')
                digest.update(block)
                stream.write(block)
        if not size:
            raise ValueError('The selected file is empty.')
        with registry() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT * FROM uploads WHERE category=? AND digest=?',(category,digest.hexdigest())).fetchone()
            if existing and (existing['status'] in {'queued','indexing'} or (Path(existing['root'])/existing['path']).is_file()):
                stage.unlink()
                return current_upload_records([existing])[0]
            pending = db.execute("SELECT count(*) FROM uploads WHERE status IN ('queued','indexing')").fetchone()[0]
            if pending >= 100:
                raise HTTPException(429,'Upload processing queue is full. Wait for existing files to finish.')
            if existing:
                identifier=existing['id']
                db.execute("UPDATE uploads SET staging=?,root=?,status='queued',error='',chunks=0 WHERE id=?",(str(stage),config.projects[category],identifier))
            else:
                db.execute('INSERT INTO uploads(id,category,filename,path,root,staging,digest,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
                    (identifier,category,name,stored,config.projects[category],str(stage),digest.hexdigest(),'queued',datetime.now(timezone.utc).isoformat()))
            row = db.execute('SELECT * FROM uploads WHERE id=?',(identifier,)).fetchone()
        persisted = True
        enqueue(identifier)
        return public(row)
    except Exception:
        if not persisted:
            stage.unlink(missing_ok=True)
        raise
    finally:
        await file.close()


@router.post('/{identifier}/retry',status_code=202)
def retry_upload(identifier: str):
    with registry() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT * FROM uploads WHERE id=?',(identifier,)).fetchone()
        if not row:
            raise HTTPException(404,'Upload not found.')
        if row['status'] not in {'failed','indexed'} or current_upload_records([row])[0]['status']=='indexed':
            raise ValueError('Only failed or unindexed uploads can be retried.')
        pending = db.execute("SELECT count(*) FROM uploads WHERE status IN ('queued','indexing')").fetchone()[0]
        if pending>=100:
            raise HTTPException(429,'Upload processing queue is full. Wait for existing files to finish.')
        db.execute("UPDATE uploads SET status='queued',error='' WHERE id=? AND status IN ('failed','indexed')",(identifier,))
    enqueue(identifier)
    return {**public(row),'status':'queued','error':''}
