"""Explicit background refresh and side-by-side local RAG rebuilds."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import shutil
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
from rag.source_groups import SOURCE_GROUPS, group_projects

logger=logging.getLogger(__name__)
router=APIRouter(prefix='/api/rag/maintenance',tags=['Index maintenance'])
_executor=None
_executor_lock=threading.Lock()
_project_progress_lock=threading.Lock()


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
            created_at TEXT,finished_at TEXT,error TEXT,report TEXT,backup TEXT,target TEXT,base TEXT,
            project_progress TEXT NOT NULL DEFAULT '{}')''')
        columns={row[1] for row in connection.execute('PRAGMA table_info(jobs)')}
        if 'project_progress' not in columns:
            connection.execute("ALTER TABLE jobs ADD COLUMN project_progress TEXT NOT NULL DEFAULT '{}'")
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
        if os.name=='nt':
            import msvcrt
            handle.seek(0,os.SEEK_END)
            if handle.tell()==0:
                handle.write(b'0');handle.flush()
            handle.seek(0)
            try:msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
            except OSError:
                yield False;return
        else:
            import fcntl
            try:fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                yield False;return
        try:yield True
        finally:
            if os.name=='nt':
                handle.seek(0)
                msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
            else:
                fcntl.flock(handle.fileno(),fcntl.LOCK_UN)


def public(row):
    if row is None:return None
    result={key:row[key] for key in ('id','mode','status','phase','processed','total','created_at','finished_at','error','backup')}
    result['report']=json.loads(row['report'] or '{}')
    result['project_progress']=json.loads(row['project_progress'] or '{}')
    return result


def update(identifier,**fields):
    for key in ('report','project_progress'):
        if key in fields:fields[key]=json.dumps(fields[key])
    with db() as connection:
        connection.execute('UPDATE jobs SET '+','.join(key+'=?' for key in fields)+' WHERE id=?',(*fields.values(),identifier))


def update_project_progress(identifier,project,processed,total,phase,current_files=None):
    with _project_progress_lock:
        with db() as connection:
            row=connection.execute('SELECT project_progress FROM jobs WHERE id=?',(identifier,)).fetchone()
        values=json.loads(row[0] or '{}') if row else {}
        values[project]={'processed':processed,'total':total,'phase':phase,'current_files':current_files or []}
        update(identifier,project_progress=values)


def sanitized(report):
    errors=[]
    for item in report.get('errors',[]):
        match=re.match(r'^(.*?):\s*([A-Za-z][\w.]*)\s*:',item)
        if match:
            label,error_type=match.groups()
            errors.append(f'{label}: {error_type}; inspect the server logs for details.')
        else:
            label=item.split(':',1)[0]
            errors.append(f'{label}: source unavailable; inspect the server logs for details.')
    return {**report,'errors':errors}


def remove_old_indexes(base,target):
    """Remove only prior local index directories after the replacement is active."""
    base,target=Path(base).resolve(),Path(target).resolve()
    for candidate in base.parent.iterdir():
        if candidate.resolve()==target or candidate.is_symlink():continue
        if candidate.name!=base.name and not candidate.name.startswith(base.name+'.rebuild-'):continue
        if candidate.parent.resolve()!=base.parent or not candidate.is_dir():continue
        shutil.rmtree(candidate)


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
                def project_progress(project,processed,total,phase,current_files=None):
                    update_project_progress(identifier,project,processed,total,phase,current_files)
                report=sync(service.store,progress=progress,project_progress=project_progress)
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
                    update(identifier,target=str(target),backup=None,phase='Creating a replacement index')
                    replacement=Service(replace(base,directory=target,control_directory=None,auto_refresh=False))
                    def project_progress(project,processed,total,phase,current_files=None):
                        update_project_progress(identifier,project,processed,total,phase,current_files)
                    report=sync(replacement.store,progress=progress,project_progress=project_progress)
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
                    # Once the clean index is active, remove the old index and
                    # earlier rebuilds so stale indexed content is not retained.
                    remove_old_indexes(base.directory,target)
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
    source_paths={group:[config.projects[name] for name in sorted(group_projects(group,config.projects))]
                  for group in SOURCE_GROUPS}
    return {'backend':config.backend,'rebuild_supported':config.backend=='local','active_job':public(active),
            'last_job':public(last),'source_paths':source_paths}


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
        projects={name:{'processed':0,'total':0,'phase':'Queued'} for name in config.projects}
        connection.execute('INSERT INTO jobs (id,mode,status,phase,processed,total,created_at,finished_at,error,report,backup,target,base,project_progress) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (identifier,payload.mode,'queued','Queued',0,0,now(),None,'','{}',None,None,str(config.directory),json.dumps(projects)))
        row=connection.execute('SELECT * FROM jobs WHERE id=?',(identifier,)).fetchone()
    enqueue(identifier)
    return public(row)
