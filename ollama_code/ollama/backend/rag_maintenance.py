"""Explicit background refresh and side-by-side local RAG rebuilds."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import sqlite3
import threading
from types import SimpleNamespace
from typing import Literal
import uuid

from fastapi import APIRouter, HTTPException
from backend.schemas import InputModel
from project_paths import DATA_DIR
from rag.active_index import active_directory, select_directory
from rag.config import load_config
from rag.ingestion import sync, writer_lock
from rag.service import Service, get_service

logger=logging.getLogger(__name__)
router=APIRouter(prefix='/api/rag/maintenance',tags=['Index maintenance'])
_executor=None
_executor_lock=threading.Lock()


class MaintenanceRequest(InputModel):
    mode: Literal['refresh','rebuild']
    confirmed: bool=False


def now():return datetime.now(timezone.utc).isoformat()


def database_path():return DATA_DIR/'indexes'/'rag_jobs.sqlite3'


@contextmanager
def db():
    path=database_path();path.parent.mkdir(parents=True,exist_ok=True)
    connection=sqlite3.connect(path,timeout=30);connection.row_factory=sqlite3.Row
    try:
        connection.execute('''CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY,mode TEXT,status TEXT,phase TEXT,processed INTEGER,total INTEGER,
            created_at TEXT,finished_at TEXT,error TEXT,report TEXT,backup TEXT,target TEXT,base TEXT)''')
        yield connection
        connection.commit()
    except Exception:
        connection.rollback();raise
    finally:connection.close()


@contextmanager
def job_lock():
    """One maintenance worker across API processes; abandoned jobs are detectable."""
    path=database_path().parent/'rag-maintenance.lock';path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('a+b') as handle:
        import fcntl
        try:fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            yield False;return
        try:yield True
        finally:fcntl.flock(handle.fileno(),fcntl.LOCK_UN)


def public(row):
    if row is None:return None
    result={key:row[key] for key in ('id','mode','status','phase','processed','total','created_at','finished_at','error','backup')}
    result['report']=json.loads(row['report'] or '{}')
    return result


def update(identifier,**fields):
    if 'report' in fields:fields['report']=json.dumps(fields['report'])
    with db() as connection:
        connection.execute('UPDATE jobs SET '+','.join(key+'=?' for key in fields)+' WHERE id=?',(*fields.values(),identifier))


def sanitized(report):
    return {**report,'errors':[item.split(':',1)[0]+': indexing failed; inspect the server logs.' for item in report.get('errors',[])]}


def run_job(identifier):
    with job_lock() as locked:
        if not locked:return
        with db() as connection:
            row=connection.execute('SELECT * FROM jobs WHERE id=?',(identifier,)).fetchone()
            if not row or row['status']!='queued':return
            connection.execute("UPDATE jobs SET status='running',phase='Waiting for the index writer' WHERE id=?",(identifier,))
        switched=False
        try:
            base=load_config(resolve_active=False)
            if str(base.directory)!=row['base']:
                raise ValueError('Index configuration changed while the job was queued')
            def progress(processed,total,phase):
                update(identifier,processed=processed,total=total,phase=phase)
            if row['mode']=='refresh':
                service=get_service()
                report=sync(service.store,progress=progress)
                counts=service.store.counts()
            else:
                if base.backend!='local':raise ValueError('Full rebuild requires a local index')
                current=active_directory(base.directory)
                current.mkdir(parents=True,exist_ok=True)
                old=SimpleNamespace(lock=threading.RLock(),config=replace(base,directory=current))
                # Block upload/CLI writers to the prior index while building.
                # Existing readers keep using it; no live Chroma files are moved.
                with writer_lock(old):
                    target=base.directory.parent/(base.directory.name+'.rebuild-'+identifier)
                    target.mkdir(exist_ok=False)
                    update(identifier,target=str(target),backup=str(current),phase='Creating a replacement index')
                    replacement=Service(replace(base,directory=target,control_directory=None,auto_refresh=False))
                    report=sync(replacement.store,progress=progress)
                    counts=replacement.store.counts()
                    if report['errors']:
                        logger.warning('Replacement index incomplete: %s',report['errors'])
                        update(identifier,status='failed',finished_at=now(),phase='Rebuild stopped',
                               error='Some files could not be indexed. The previous index remains active.',
                               report=sanitized({**report,**counts}))
                        return
                    if active_directory(base.directory)!=current:
                        raise ValueError('Active index changed during the rebuild')
                    update(identifier,phase='Switching to the completed index',report={**report,**counts})
                    select_directory(base.directory,target)
                    switched=True
            if report['errors']:logger.warning('Index refresh errors: %s',report['errors'])
            update(identifier,status='failed' if report['errors'] else 'succeeded',finished_at=now(),
                   phase='Completed with file errors' if report['errors'] else 'Completed',
                   error='Some files could not be indexed. Review the source files and server logs.' if report['errors'] else '',
                   report=sanitized({**report,**counts}))
        except Exception:
            logger.exception('RAG maintenance failed id=%s',identifier)
            # A committed pointer switch is retained even if reporting failed;
            # startup recovery checks the pointer rather than rolling it back.
            update(identifier,status='succeeded' if switched else 'failed',finished_at=now(),
                   phase='Completed' if switched else 'Stopped',
                   error='' if switched else 'Index maintenance failed. Check the embedding service and server logs. The previous index was retained.')


def enqueue(identifier):
    global _executor
    with _executor_lock:
        if _executor is None:_executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix='rag-maintenance')
        _executor.submit(run_job,identifier)


def resume_maintenance():
    with job_lock() as locked:
        if not locked:return
        with db() as connection:
            rows=connection.execute("SELECT * FROM jobs WHERE status='running'").fetchall()
            for row in rows:
                try:switched=bool(row['target']) and str(active_directory(Path(row['base'])))==row['target']
                except Exception:switched=False
                connection.execute('UPDATE jobs SET status=?,phase=?,finished_at=?,error=? WHERE id=?',
                    ('succeeded' if switched else 'failed','Completed' if switched else 'Interrupted',now(),
                     '' if switched else 'The job was interrupted. The prior index remains active; start a new job.',row['id']))
            queued=[row['id'] for row in connection.execute("SELECT id FROM jobs WHERE status='queued'")]
    for identifier in queued:enqueue(identifier)


def close_maintenance():
    global _executor
    with _executor_lock:executor,_executor=_executor,None
    if executor:executor.shutdown(wait=True)


@router.get('')
def maintenance_status():
    config=load_config(resolve_active=False)
    with db() as connection:
        active=connection.execute("SELECT * FROM jobs WHERE status IN ('queued','running') ORDER BY created_at DESC LIMIT 1").fetchone()
        last=connection.execute('SELECT * FROM jobs ORDER BY created_at DESC LIMIT 1').fetchone()
    return {'backend':config.backend,'rebuild_supported':config.backend=='local','active_job':public(active),'last_job':public(last)}


@router.post('',status_code=202)
def start_maintenance(payload:MaintenanceRequest):
    config=load_config(resolve_active=False)
    if payload.mode=='rebuild':
        if config.backend!='local':raise HTTPException(400,'PostgreSQL full rebuild requires an operator-managed replacement schema. Refresh changed files is available.')
        if not payload.confirmed:raise HTTPException(400,'Confirm rebuilding all configured categories. Source files are preserved.')
    identifier=uuid.uuid4().hex
    with db() as connection:
        connection.execute('BEGIN IMMEDIATE')
        active=connection.execute("SELECT id FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone()
        if active:raise HTTPException(409,'An index maintenance job is already running.')
        connection.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (identifier,payload.mode,'queued','Queued',0,0,now(),None,'','{}',None,None,str(config.directory)))
        row=connection.execute('SELECT * FROM jobs WHERE id=?',(identifier,)).fetchone()
    enqueue(identifier)
    return public(row)
