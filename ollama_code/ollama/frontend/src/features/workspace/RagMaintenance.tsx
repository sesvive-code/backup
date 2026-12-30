import {notifyWorkspaceChanged,useWorkspaceRevision} from '../../freshness';
import {useEffect,useRef,useState} from 'react';
import {api} from '../../api';
import './rag-maintenance.css';

type Mode='refresh'|'rebuild';
type Job={id:string;mode:Mode;status:'queued'|'running'|'succeeded'|'failed';phase:string;processed:number;total:number;created_at:string;finished_at:string|null;error:string;report?:{added?:number;updated?:number;unchanged?:number;deleted?:number;errors?:string[];files?:number;chunks?:number};backup:string|null};
type Maintenance={backend:'local'|'postgres';rebuild_supported:boolean;active_job:Job|null;last_job:Job|null};
const count=(value:number)=>value.toLocaleString();
const title=(mode:Mode)=>mode==='rebuild'?'Full RAG rebuild':'Changed-file refresh';

export default function RagMaintenance({onComplete}:{onComplete:()=>void}){
 const revision=useWorkspaceRevision('maintenance');
 const [data,setData]=useState<Maintenance>(),[error,setError]=useState(''),[posting,setPosting]=useState<Mode|null>(null),[review,setReview]=useState(false),[reload,setReload]=useState(0),[loading,setLoading]=useState(true);
 const onCompleteRef=useRef(onComplete),notified=useRef(new Set<string>()),mounted=useRef(true);
 onCompleteRef.current=onComplete;
 useEffect(()=>{mounted.current=true;return()=>{mounted.current=false}},[]);
 useEffect(()=>{const c=new AbortController();let timer:ReturnType<typeof setTimeout>;
  async function load(){try{const result=await api<Maintenance>('/rag/maintenance',{signal:c.signal});if(c.signal.aborted)return;setData(result);setError('');setLoading(false);const job=result.last_job;if(job?.status==='succeeded'&&!notified.current.has(job.id)){notified.current.add(job.id);onCompleteRef.current();notifyWorkspaceChanged()}if(result.active_job)timer=setTimeout(load,2000)}catch(e){if(!c.signal.aborted){setError((e as Error).message);setLoading(false)}}}
  setLoading(true);void load();return()=>{c.abort();clearTimeout(timer)}
 },[reload,revision]);
 async function start(mode:Mode){if(posting||data?.active_job)return;setPosting(mode);setError('');try{const job=await api<Job>('/rag/maintenance',{method:'POST',body:JSON.stringify({mode,...(mode==='rebuild'?{confirmed:true}:{})})});if(!mounted.current)return;setReview(false);setData(previous=>previous?{...previous,active_job:job,last_job:job}:previous);setReload(value=>value+1)}catch(e){if(mounted.current)setError((e as Error).message)}finally{if(mounted.current)setPosting(null)}}
 const job=data?.active_job||data?.last_job;
 const active=!!data?.active_job,disabled=loading||!!posting||active;
 const progress=job&&job.total>0?Math.min(job.total,Math.max(0,job.processed)):null;
 return <section className="rag-maintenance" aria-labelledby="rag-maintenance-title">
  <header className="rag-maintenance-heading"><div><span className="eyebrow">Index management</span><h2 id="rag-maintenance-title">Keep your knowledge current.</h2><p>Refresh changed sources or build a fresh index across all configured categories.</p></div><span className="rag-backend">{data?data.backend==='local'?'Local RAG':'PostgreSQL RAG':'Checking index…'}</span></header>
  <div className="rag-maintenance-actions"><button type="button" className="primary" disabled={disabled||!data} onClick={()=>void start('refresh')}>{posting==='refresh'?'Starting refresh…':'Refresh changed files'}</button><button type="button" disabled={disabled||!data?.rebuild_supported} onClick={()=>setReview(true)}>{posting==='rebuild'?'Starting rebuild…':'Rebuild all RAG'}</button><button type="button" className="rag-status-refresh" disabled={loading||!!posting} onClick={()=>setReload(value=>value+1)}>Refresh job status</button></div>
  <p className="rag-maintenance-note">Source documents and upload history are preserved. A full rebuild keeps the previous index active until the replacement succeeds.</p>
  {data&&!data.rebuild_supported&&<p className="rag-maintenance-note">Full rebuilds for PostgreSQL require an operator-managed schema rebuild. You can refresh changed files here.</p>}
  {error&&<p className="notice" role="alert">{error} <button type="button" onClick={()=>setReload(value=>value+1)}>Retry status</button></p>}
  {!data&&loading&&<p role="status" className="rag-maintenance-note">Loading index controls…</p>}
  {review&&!active&&<section className="rag-rebuild-review" aria-labelledby="rag-rebuild-review-title"><span className="eyebrow">Review before starting</span><h3 id="rag-rebuild-review-title">Build a fresh RAG index?</h3><p>This reads all configured ratebooks, rating documents, code and general knowledge. Your original files and upload history stay in place. The current index is retained as a backup, and the app switches only after a successful rebuild.</p><div><button type="button" className="primary" disabled={disabled} onClick={()=>void start('rebuild')}>Confirm rebuild</button><button type="button" disabled={!!posting} onClick={()=>setReview(false)}>Cancel</button></div></section>}
  {job&&<section className={'rag-job rag-job-'+job.status} aria-label="RAG maintenance job" aria-live="polite"><div className="rag-job-heading"><strong>{title(job.mode)}</strong><span>{job.status==='succeeded'?'Completed':job.status==='failed'?'Needs attention':job.status==='queued'?'Queued':'In progress'}</span></div><p>{job.phase|| (job.status==='queued'?'Waiting to begin…':job.status==='succeeded'?'Indexing completed.':'Processing source files…')}</p>{active&&progress!==null&&<div className="rag-job-progress"><progress aria-label="Source files processed" value={progress} max={job.total}/><span>{count(progress)} / {count(job.total)} files</span></div>}{job.status==='succeeded'&&job.report&&<dl className="rag-job-summary">{typeof job.report.files==='number'&&<div><dt>Indexed files</dt><dd>{count(job.report.files)}</dd></div>}{typeof job.report.chunks==='number'&&<div><dt>Indexed chunks</dt><dd>{count(job.report.chunks)}</dd></div>}{typeof job.report.added==='number'&&<div><dt>Added</dt><dd>{count(job.report.added)}</dd></div>}{typeof job.report.updated==='number'&&<div><dt>Updated</dt><dd>{count(job.report.updated)}</dd></div>}</dl>}{job.status==='failed'&&<><p className="rag-job-error" role="alert">{job.error||'Indexing did not complete. Check the server logs and try again.'}</p>{job.mode==='rebuild'&&<p className="rag-maintenance-note">The previous index has been retained.</p>}</>}{!!job.report?.errors?.length&&<details><summary>Files needing attention ({job.report.errors.length})</summary><ul>{job.report.errors.map((message,index)=><li key={index}>{message}</li>)}</ul></details>}{job.backup&&<details><summary>Previous index backup</summary><p className="rag-backup-path">{job.backup}</p></details>}{job.finished_at&&<small className="rag-job-time">Finished {new Date(job.finished_at).toLocaleString()}</small>}</section>}
 </section>
}
