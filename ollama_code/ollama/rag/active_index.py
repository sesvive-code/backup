"""Atomic local-index selection. Previous directories remain available as backups."""
import json
import os
from pathlib import Path
import uuid


def pointer_path(base):
    base=Path(base).resolve()
    return base.parent / (base.name+'.active.json')


def active_directory(base):
    base=Path(base).resolve()
    pointer=pointer_path(base)
    if not pointer.exists():
        return base
    data=json.loads(pointer.read_text())
    name=data.get('directory','')
    if not isinstance(name,str) or not name.startswith(base.name+'.rebuild-') or Path(name).name!=name or '/' in name or '\\' in name:
        raise ValueError('Invalid active index selection')
    target=(base.parent/name).resolve()
    if target.parent!=base.parent or not target.is_dir():
        raise ValueError('Active index directory is unavailable')
    return target


def select_directory(base,target):
    base,target=Path(base).resolve(),Path(target).resolve()
    if target.parent!=base.parent or not target.name.startswith(base.name+'.rebuild-') or not target.is_dir():
        raise ValueError('Invalid replacement index directory')
    pointer=pointer_path(base)
    pointer.parent.mkdir(parents=True,exist_ok=True)
    temporary=pointer.with_name(pointer.name+'.tmp-'+uuid.uuid4().hex)
    try:
        with temporary.open('x') as stream:
            json.dump({'directory':target.name},stream)
            stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,pointer)
    finally:
        temporary.unlink(missing_ok=True)
