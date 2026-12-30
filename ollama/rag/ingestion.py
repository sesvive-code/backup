import hashlib
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import contextmanager
import os
from pathlib import Path
import threading
import time
from collections import deque
from .access import files, SECRET_VALUE
from .chunking import VERSION, chunk_file_with_data, useful_chunk_text


def source_type_for(config, project, path=None):
    """Resolve the stable source family stored with each indexed chunk."""
    configured = getattr(config, 'project_source_types', {}).get(project)
    if configured:
        return configured
    name = project.lower()
    if 'ratebook' in name or 'rate_book' in name or (path and Path(path).suffix.lower() == '.xml'):
        return 'ratebook'
    if 'code' in name or (path and Path(path).suffix.lower() in {'.gs', '.gsx', '.java'}):
        return 'code'
    return 'docs'


@contextmanager
def writer_lock(store, waiting=None):
    """Serialize CLI and automatic refresh writers across local processes."""
    if hasattr(store, 'writer_lock'):
        with store.writer_lock(waiting=waiting):
            yield
        return
    acquired=False
    while not acquired:
        acquired=store.lock.acquire(timeout=0.5)
        if not acquired and waiting:waiting()
    try:
        with open(store.config.directory/'ingestion.lock','a+b') as handle:
            if os.name=='posix':
                import fcntl
                while True:
                    try:
                        fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if waiting:waiting()
                        time.sleep(0.5)
            elif os.name=='nt':
                import msvcrt
                handle.seek(0,os.SEEK_END)
                if handle.tell()==0:
                    handle.write(b'0');handle.flush()
                handle.seek(0)
                while True:
                    try:
                        msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
                        break
                    except OSError:
                        if waiting:waiting()
                        time.sleep(0.5)
            try:yield
            finally:
                if os.name=='posix':fcntl.flock(handle.fileno(),fcntl.LOCK_UN)
                elif os.name=='nt':
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
    finally:
        store.lock.release()


def sync(store,projects=None,force=False,progress=None,project_progress=None,*,unindexed_only=False):
    report={'added':0,'updated':0,'deleted':0,'unchanged':0,'duplicates':0,'errors':[]}
    config=store.config
    workers=getattr(config,'index_workers',4)
    allowed=set(config.projects) if projects is None else set(projects)
    if allowed-set(config.projects):raise ValueError('Unapproved project')
    hashes=set();hash_lock=threading.Lock();progress_lock=threading.Lock()
    chunking_span=[None,None]
    pending_files=[]
    if progress:progress(0,0,'Waiting for the index writer')
    if project_progress:
        for project in config.projects:
            if project in allowed:project_progress(project,0,0,'Waiting for writer')
    last_wait_report=[0.0]
    def report_waiting():
        now=time.monotonic()
        if now-last_wait_report[0]<2:return
        last_wait_report[0]=now
        elapsed=int(now-wait_started)
        if progress:progress(0,0,f'Waiting for another index writer ({elapsed}s)')
        if project_progress:
            for project in config.projects:
                if project not in allowed:continue
                project_progress(project,0,0,'Waiting for writer')
    wait_started=time.monotonic()
    with writer_lock(store,waiting=report_waiting):
        if config.control_directory:
            from .active_index import active_directory
            if active_directory(config.control_directory)!=config.directory:
                raise ValueError('Active index changed; rerun indexing against the current configuration')
        states=store.file_state()
        plans={}
        for project in config.projects:
            if project not in allowed:continue
            if progress:progress(0,0,'Scanning source folders')
            if project_progress:project_progress(project,0,0,'Scanning')
            root=Path(config.projects[project])
            paths=files(root,config.max_file_bytes,getattr(config,'project_extensions',{}).get(project))
            plans[project]=[path for path in paths
                            if not unindexed_only or (project,str(path.relative_to(root))) not in states]
            if project_progress:project_progress(project,0,len(plans[project]),'Queued' if plans[project] else 'Complete')
        total=sum(len(paths) for paths in plans.values());processed=0
        if progress:progress(processed,total,'Reading source files')
        freshness=(store.file_freshness() if hasattr(store,'file_freshness') else
                   {key:(digest,parser,None,None) for key,(digest,parser) in states.items()})
        roots={name:Path(config.projects[name]) for name in plans}
        contracts={name:VERSION+':'+hashlib.sha256(
            f'{roots[name].resolve()}:{config.max_chunk_tokens}:{source_type_for(config,name)}'.encode()).hexdigest()[:16] for name in plans}
        project_processed={name:0 for name in plans}
        project_locks={name:threading.Lock() for name in plans}
        active_files={name:set() for name in plans}
        seen=set()
        schedulable=deque()
        for project,paths in plans.items():
            root=roots[project]
            if not root.is_dir():
                report['errors'].append(f'{project}: root missing; preserving its existing index')
                if project_progress:project_progress(project,0,len(paths),'Unavailable')
                continue
            seen.update((project,str(path.relative_to(root))) for path in paths)
            if project_progress:project_progress(project,0,len(paths),'Queued' if paths else 'Complete')
            if paths:schedulable.append((project,iter(paths)))

        def index_file(project,path):
            nonlocal processed
            root=roots[project];relative=str(path.relative_to(root));key=(project,relative)
            duplicate=False
            with progress_lock:
                if progress:progress(processed,total,f'Indexing {project}/{relative}')
            with project_locks[project]:
                active_files[project].add(relative)
                if project_progress:
                    project_progress(project,project_processed[project],len(plans[project]),'Indexing',sorted(active_files[project]))
            try:
                before=path.stat()
                cached=freshness.get(key)
                if (not force and cached and cached[1]==contracts[project] and
                        cached[2]==before.st_mtime_ns and cached[3]==before.st_size):
                    # The persisted stat signature lets refresh skip reading and
                    # hashing unchanged files. Legacy rows hash once to seed it.
                    with hash_lock:
                        duplicate=cached[0] in hashes
                        hashes.add(cached[0])
                    after=path.stat()
                    if (before.st_mtime_ns,before.st_size)!=(after.st_mtime_ns,after.st_size):
                        raise RuntimeError('File changed during freshness check; retry on next index job')
                    return 'unchanged',duplicate,None,None
                digest=hashlib.sha256(path.read_bytes()).hexdigest()
                with hash_lock:
                    duplicate=digest in hashes
                    hashes.add(digest)
                if not force and states.get(key)==(digest,contracts[project]):
                    after=path.stat()
                    if (before.st_mtime_ns,before.st_size)!=(after.st_mtime_ns,after.st_size):
                        raise RuntimeError('File changed during freshness check; retry on next index job')
                    store.touch_file(project,relative,after)
                    return 'unchanged',duplicate,None,None
                chunk_started=time.perf_counter()
                chunks,ratebook_data=chunk_file_with_data(path,project,root,config.max_chunk_tokens)
                with progress_lock:
                    chunking_span[0]=chunk_started if chunking_span[0] is None else min(chunking_span[0],chunk_started)
                    chunking_span[1]=time.perf_counter()
                unique_chunks=[];chunk_hashes=set()
                for chunk in chunks:
                    chunk.text=useful_chunk_text(chunk.text)
                    if not chunk.text or SECRET_VALUE.search(chunk.text):
                        continue
                    chunk.finish()
                    content_hash=chunk.meta.get('content_hash')
                    if content_hash in chunk_hashes:
                        continue
                    chunk_hashes.add(content_hash)
                    unique_chunks.append(chunk)
                chunks=unique_chunks
                stat=path.stat()
                if (before.st_mtime_ns,before.st_size)!=(stat.st_mtime_ns,stat.st_size):
                    raise RuntimeError('File changed during ingestion; retry on next refresh')
                for chunk in chunks:
                    chunk.meta.update(file_hash=digest,mtime_ns=stat.st_mtime_ns,file_size=stat.st_size,
                                      source_root=str(root.resolve()),source_type=source_type_for(config,project,path))
                    chunk.finish()
                item={'project':project,'path':relative,'file_hash':digest,'parser':contracts[project],
                      'mtime_ns':stat.st_mtime_ns,'file_size':stat.st_size,'chunks':chunks,
                      'ratebook_data':ratebook_data}
                return 'updated' if key in states else 'added',duplicate,None,item
            except Exception as exc:
                return None,duplicate,f'{project}/{relative}: {type(exc).__name__}: {exc}',None
            finally:
                with progress_lock:
                    processed+=1
                    if progress:progress(processed,total,f'Processed {project}/{relative}')
                with project_locks[project]:
                    active_files[project].discard(relative)
                    project_processed[project]+=1
                    done=project_processed[project]
                    current=sorted(active_files[project])
                    phase='Complete' if done==len(plans[project]) else 'Indexing' if current else 'Waiting for worker'
                    if project_progress:project_progress(project,done,len(plans[project]),phase,current)

        # Allow several files from a single project to index concurrently too;
        # otherwise a common one-project CLI run would use only one worker.
        # The number of submitted tasks stays bounded by the worker count.
        with ThreadPoolExecutor(max_workers=max(1,workers),thread_name_prefix='rag-index') as pool:
            pending=set()
            def submit_next():
                while schedulable:
                    project,iterator=schedulable.popleft()
                    try:path=next(iterator)
                    except StopIteration:continue
                    pending.add(pool.submit(index_file,project,path))
                    try:schedulable.append((project,iterator))
                    except Exception:pass
                    return True
                return False
            for _ in range(min(workers,len(schedulable))):submit_next()
            while pending:
                completed,pending=wait(pending,return_when=FIRST_COMPLETED)
                for future in completed:
                    action,duplicate,error,item=future.result()
                    if duplicate:report['duplicates']+=1
                    if error:report['errors'].append(error)
                    elif item is not None:
                        pending_files.append((action,item))
                    elif action=='unchanged':
                        report['unchanged']+=1
                    submit_next()

        if pending_files:
            if hasattr(store,'replace_files_bulk'):
                try:
                    entries=[item for _,item in pending_files]
                    chunking_seconds=(chunking_span[1]-chunking_span[0]) if chunking_span[0] is not None else 0.0
                    store.replace_files_bulk(entries,chunking_seconds=chunking_seconds,progress=progress)
                    for action,_ in pending_files:
                        report[action]+=1
                except Exception as exc:
                    report['errors'].append(f'Bulk embedding/index write: {type(exc).__name__}: {exc}')
            else:
                write_total=len(pending_files)
                for done,(action,item) in enumerate(pending_files,1):
                    project,path=item['project'],item['path']
                    if progress:progress(done-1,write_total,f'Writing index for {project}/{path}')
                    try:
                        store.replace_file(item['project'],item['path'],item['file_hash'],item['parser'],
                                           item['chunks'],mtime_ns=item['mtime_ns'],file_size=item['file_size'])
                        report[action]+=1
                    except Exception as exc:
                        report['errors'].append(f'{project}/{path} index write: {type(exc).__name__}: {exc}')
                    if progress:progress(done,write_total,f'Finished writing index for {project}/{path}')
        else:
            chunking_seconds=(chunking_span[1]-chunking_span[0]) if chunking_span[0] is not None else 0.0
            print(f'[rag-index] files=0 chunks=0 chunking={chunking_seconds:.2f}s embedding=0.00s '
                  'chroma_add=0.00s total=0.00s chunks_per_second=0.00')
        if not unindexed_only:
            for old_project,old_path in states:
                if old_project in roots and roots[old_project].is_dir() and (old_project,old_path) not in seen:
                    store.delete_file(old_project,old_path);report['deleted']+=1
    return report
