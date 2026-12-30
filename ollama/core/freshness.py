"""Read-only revision tokens shared by UI refresh and assistant source checks."""
import hashlib
import json
from pathlib import Path
import sqlite3
from rag.access import files
from rag.config import load_config


def token(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()


def source_revisions(config):
    revisions={}
    for project,root in sorted(config.projects.items()):
        entries=[]
        for path in files(root,config.max_file_bytes):
            try:
                stat=path.stat()
                entries.append((str(path.relative_to(Path(root))),stat.st_mtime_ns,stat.st_size,stat.st_ino))
            except OSError:continue
        revisions[project]=token((root,Path(root).is_dir(),sorted(entries)))
    return revisions


def index_revision(config):
    try:
        if config.backend=='local':
            path=config.directory/'manifest.sqlite3'
            if not path.exists():return token((str(config.directory),'empty'))
            connection=sqlite3.connect(f'{path.as_uri()}?mode=ro',uri=True,timeout=2)
            try:
                generation=connection.execute("SELECT value FROM state WHERE key='generation'").fetchone()
                return token((str(config.directory),generation[0] if generation else '0'))
            finally:connection.close()
        from rag.service import get_service
        return token((config.backend,config.postgres_schema,get_service().store.generation()))
    except Exception:
        return token((str(config.directory),'unavailable'))


def knowledge_revision():
    try:
        config=load_config()
        return token((source_revisions(config),index_revision(config)))
    except Exception:
        return 'unavailable'
