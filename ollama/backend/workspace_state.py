"""Lightweight polling revisions; no provider reads or model generation."""
import sqlite3
import threading
from fastapi import APIRouter
from backend.catalog_api import get_catalog
from core.ask_ratebook import RatebookError
from core.freshness import source_revisions,index_revision,token
from rag.config import load_config
from project_paths import DATA_DIR

router=APIRouter(prefix='/api/workspace',tags=['Workspace freshness'])
_lock=threading.Lock()
_catalog_revisions={}


def registry_revision(path,table):
    if not path.exists():return 'empty'
    try:
        db=sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro',uri=True,timeout=2)
        try:
            # Status/progress/count changes matter even when the row count stays fixed.
            return token(db.execute(f'SELECT * FROM {table} ORDER BY id').fetchall())
        finally:db.close()
    except sqlite3.Error:return 'unavailable'


@router.get('/state')
def workspace_state():
    config=load_config()
    sources=source_revisions(config)
    versions={'sources':token(sources),'index':index_revision(config)}
    with _lock:
        for dataset in ('local',):
            try:
                catalog=get_catalog(dataset)
                if dataset=='local':signature=sources.get('ratebooks','empty')
                else:
                    signature=source_revisions(type('Roots',(),{'projects':{'demo':str(catalog.directory)},'max_file_bytes':config.max_file_bytes})())['demo']
                key=(dataset,str(catalog.directory))
                if _catalog_revisions.get(key)!=signature:
                    catalog.refresh(force=True)
                    _catalog_revisions[key]=signature
                versions['catalog:'+dataset]=token((str(catalog.directory),catalog.generation()))
            except (OSError,ValueError,RuntimeError,RatebookError):versions['catalog:'+dataset]='unavailable'
    versions['uploads']=registry_revision(DATA_DIR/'indexes'/'uploads.sqlite3','uploads')
    versions['maintenance']=registry_revision(DATA_DIR/'indexes'/'rag_jobs.sqlite3','jobs')
    return {'versions':versions}
