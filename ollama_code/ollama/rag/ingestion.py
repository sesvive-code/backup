import hashlib
from contextlib import contextmanager
import os
from pathlib import Path
from .access import files, SECRET_VALUE
from .chunking import chunk_file, VERSION


@contextmanager
def writer_lock(store):
    """Serialize CLI and automatic refresh writers across local processes."""
    if hasattr(store, 'writer_lock'):
        with store.writer_lock():
            yield
        return
    with store.lock:
        with open(store.config.directory/'ingestion.lock','a+b') as handle:
            if os.name=='posix':
                import fcntl
                fcntl.flock(handle.fileno(),fcntl.LOCK_EX)
            try:yield
            finally:
                if os.name=='posix':fcntl.flock(handle.fileno(),fcntl.LOCK_UN)


def sync(store,projects=None,force=False,progress=None):
    report={'added':0,'updated':0,'deleted':0,'unchanged':0,'duplicates':0,'errors':[]}
    config=store.config
    allowed=set(config.projects) if projects is None else set(projects)
    if allowed-set(config.projects):raise ValueError('Unapproved project')
    seen=set();hashes={}
    with writer_lock(store):
        if config.control_directory:
            from .active_index import active_directory
            if active_directory(config.control_directory)!=config.directory:
                raise ValueError('Active index changed; rerun indexing against the current configuration')
        plans={project:list(files(Path(config.projects[project]),config.max_file_bytes)) for project in sorted(allowed)}
        total=sum(len(paths) for paths in plans.values());processed=0
        if progress:progress(processed,total,'Reading source files')
        states=store.file_state()
        for project in sorted(allowed):
            root=Path(config.projects[project])
            parser_contract = VERSION + ':' + hashlib.sha256(
                f'{root.resolve()}:{config.max_chunk_tokens}'.encode()).hexdigest()[:16]
            if not root.is_dir():
                report['errors'].append(f'{project}: root missing; preserving its existing index')
                continue
            for path in plans[project]:
                relative=str(path.relative_to(root));key=(project,relative);seen.add(key)
                processed+=1
                if progress:progress(processed-1,total,f'Indexing {project}/{relative}')
                try:
                    before=path.stat()
                    digest=hashlib.sha256(path.read_bytes()).hexdigest()
                    if digest in hashes:report['duplicates']+=1
                    hashes[digest]=key
                    if not force and states.get(key)==(digest,parser_contract):
                        after = path.stat()
                        if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                            raise RuntimeError('File changed during freshness check; retry on next index job')
                        store.touch_file(project,relative,after)
                        report['unchanged']+=1;continue
                    chunks=list(chunk_file(path,project,root,config.max_chunk_tokens))
                    # Do not persist obvious credentials even in otherwise approved source files.
                    chunks=[c for c in chunks if not SECRET_VALUE.search(c.text)]
                    stat=path.stat()
                    if (before.st_mtime_ns,before.st_size)!=(stat.st_mtime_ns,stat.st_size):
                        raise RuntimeError('File changed during ingestion; retry on next refresh')
                    for chunk in chunks:
                        chunk.meta.update(file_hash=digest,mtime_ns=stat.st_mtime_ns,file_size=stat.st_size,source_root=str(root.resolve()))
                        chunk.finish()
                    store.replace_file(project,relative,digest,parser_contract,chunks)
                    report['updated' if key in states else 'added']+=1
                except Exception as exc:
                    report['errors'].append(f'{project}/{relative}: {type(exc).__name__}: {exc}')
                finally:
                    if progress:progress(processed,total,f'Processed {project}/{relative}')
            for old_project,old_path in states:
                if old_project==project and (project,old_path) not in seen:
                    store.delete_file(project,old_path);report['deleted']+=1
    return report
