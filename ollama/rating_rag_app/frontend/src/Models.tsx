import React,{useEffect,useRef,useState} from 'react';
import './index-toggle.css';

async function request(path:string,init?:RequestInit){
  const response=await fetch('/api'+path,init);
  if(!response.ok){let message=await response.text();try{message=JSON.parse(message).detail||message}catch{}throw Error(message)}
  return response.json();
}

export default function Models({config,refresh,toast}:{config:any;refresh:()=>void|Promise<unknown>;toast:(message:string)=>void}){
  const [job,setJob]=useState<any>(null);
  const [models,setModels]=useState<any>(null);
  const [estimate,setEstimate]=useState<any>(null);
  const [loading,setLoading]=useState(false);
  const [checkingStatus,setCheckingStatus]=useState(false);
  const [statusCheckedAt,setStatusCheckedAt]=useState<number|null>(null);
  const [clock,setClock]=useState(Date.now());
  const refreshRef=useRef(refresh);
  refreshRef.current=refresh;

  useEffect(()=>{
    let refreshedJobId='';
    const load=()=>request('/index/status').then((status:any)=>{
      setJob(status);
      setStatusCheckedAt(Date.now());
      if(status?.status==='complete'&&status.id&&refreshedJobId!==status.id){refreshedJobId=status.id;refreshRef.current()}
    }).catch(()=>{});
    load();
    const timer=setInterval(load,1500);
    const clockTimer=setInterval(()=>setClock(Date.now()),1000);
    request('/models').then(setModels).catch(()=>{});
    return()=>{clearInterval(timer);clearInterval(clockTimer)};
  },[]);

  useEffect(()=>{
    if(config?.code_root)request('/estimate?path='+encodeURIComponent(config.code_root)).then(setEstimate).catch((error:any)=>toast(error.message));
  },[config?.code_root]);

  const selectModel=async(selected_general:string)=>{
    try{await request('/model',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({selected_general})});await refresh()}
    catch(error:any){toast(error.message)}
  };
  const setCodeIndex=async(enabled:boolean)=>{
    try{
      await request('/code-index',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({enabled})});
      await refresh();
      toast(enabled?'Muni Gosu indexing enabled':'Muni Gosu indexing paused');
    }catch(error:any){toast(error.message)}
  };
  const run=async(mode:'refresh'|'rebuild'|'retry')=>{
    try{setLoading(true);setJob(await request('/index',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mode})}))}
    catch(error:any){toast(error.message)}finally{setLoading(false)}
  };
  const refreshModels=()=>request('/models').then(setModels).catch((error:any)=>toast(error.message));
  const refreshStatus=async()=>{
    setCheckingStatus(true);
    try{const status=await request('/index/status');setJob(status);setStatusCheckedAt(Date.now())}
    catch(error:any){toast(error.message)}finally{setCheckingStatus(false)}
  };
  const refreshStats=async()=>{
    setCheckingStatus(true);
    try{
      await refresh();
      const [status,modelData]=await Promise.all([request('/index/status'),request('/models')]);
      setJob(status);setModels(modelData);setStatusCheckedAt(Date.now());
    }catch(error:any){toast(error.message)}finally{setCheckingStatus(false)}
  };
  const elapsed=(seconds:number)=>{
    const value=Math.max(0,Math.floor(seconds));
    return `${String(Math.floor(value/60)).padStart(2,'0')}:${String(value%60).padStart(2,'0')}`;
  };
  const jobElapsed=job?.started?elapsed(((job.finished||clock/1000)-job.started)):null;
  const sourceData=config?.sources?.find((source:any)=>source.name==='workspace_data');
  const codeEnabled=config?.index_code_enabled??false;
  const busy=loading||job?.status==='queued'||job?.status==='running';
  const percent=job?.status==='running'&&job?.total?Math.min(100,(job.processed/job.total)*100):job?.status==='complete'?100:0;

  return <>
    <div className="page-heading"><div><div className="eyebrow">SYSTEM CONTROL</div><h1>Models & index</h1><p>Sources are configured automatically; no folder selection is needed.</p></div><button className="button secondary" disabled={checkingStatus} onClick={refreshStats}>{checkingStatus?'Refreshing…':'Refresh stats ↻'}</button></div>
    <div className="stats-row">
      <div className="stat-card"><span>INDEXED FILES</span><b>{config?.files??'—'}</b><small>Across configured sources</small></div>
      <div className="stat-card"><span>SEARCHABLE CHUNKS</span><b>{config?.chunks??'—'}</b><small>Retrieval passages</small></div>
      <div className="stat-card"><span>OLLAMA</span><b className="stat-status">{models?'Connected':'Checking'}</b><small>Local model runtime</small></div>
    </div>

    <div className="panel">
      <div className="panel-title"><div><h2>Chat model</h2><p>Switch the general assistant model. Rating code questions use the configured code model.</p></div><span className="mini-label">LOCAL</span></div>
      <div className="model-options">
        <button className={config?.models?.selected_general==='fast'?'model-option selected':'model-option'} onClick={()=>selectModel('fast')}><span className="radio"/><div><b>{config?.models?.fast||'Fast model'}</b><small>Fast · general questions and documents</small></div><span className="model-tag">QUICK</span></button>
        <button className={config?.models?.selected_general==='general'?'model-option selected':'model-option'} onClick={()=>selectModel('general')}><span className="radio"/><div><b>{config?.models?.general||'General model'}</b><small>More capable · choose for detailed answers</small></div><span className="model-tag">BALANCED</span></button>
      </div>
      <div className="model-foot">Code route: <b>{config?.models?.code||'Configured code model'}</b><span> · </span> Embeddings: <b>{config?.models?.embedding||'Configured embedding model'}</b></div>
    </div>

    <div className="panel">
      <div className="panel-title"><div><h2>Automatic source folders</h2><p>The app scans these configured roots when you refresh the index.</p></div><span className="mini-label">NO PICKER NEEDED</span></div>
      <div className="auto-source"><span className="source-folder-icon">DATA</span><div><b>Workspace data · all supported source files</b><small>{sourceData?.path||'Workspace data folder'}</small></div></div>
      <div className="auto-source">
        <span className="source-folder-icon gosu">.GS</span>
        <div className="source-copy"><b>Muni · Gosu source only</b><small>{config?.code_root||'Downloads/Muni'} · filters to .gs files recursively</small></div>
        <label className="index-source-toggle" title="Pause or resume indexing Muni Gosu files">
          <input type="checkbox" checked={codeEnabled} onChange={event=>setCodeIndex(event.target.checked)}/>
          <span>{codeEnabled?'Index enabled':'Index paused'}</span>
        </label>
      </div>
      {estimate&&<div className="estimate-row"><span>{estimate.files} Gosu files · {estimate.source_size_mb} MB · about {estimate.estimated_chunks} chunks · estimated index {estimate.estimated_index_mb_low}–{estimate.estimated_index_mb_high} MB</span></div>}
      <small className="fine-print">Pausing skips Muni during future refreshes and keeps its existing indexed data. Turn it back on to resume indexing.</small>
    </div>

    <div className="panel index-panel">
      <div className="panel-title"><div><h2>Knowledge index</h2><p>{config?.index_path||'App-owned persistent index'} · changed files are detected and only those are embedded.</p></div><span className={'job-pill '+(busy?'running':'')}>{job?.phase||'Ready'}</span></div>
      <div className="progress-track"><div style={{width:`${percent}%`}}/></div>
      <div className="progress-info"><span>{busy?`${job?.processed||0} / ${job?.total||'…'} ${job?.unit||'files'}`:job?.status==='complete'?`${job.report?.added||0} added · ${job.report?.updated||0} updated · ${job.report?.unchanged||0} unchanged`:job?.status==='error'?job.error:'Ready to update configured sources'}</span><span>{busy?(job?.unit==='chunks'?'Embedding batches':'Working in background'):''}</span></div>
      <div className="index-timers"><span>{busy&&jobElapsed?`Elapsed: ${jobElapsed}`:jobElapsed?`Last run: ${jobElapsed}`:'No indexing run yet'}</span><span>{statusCheckedAt?`Status checked ${elapsed((clock-statusCheckedAt)/1000)} ago`:'Status not checked yet'}</span><button className="text-button" disabled={checkingStatus} onClick={refreshStatus}>{checkingStatus?'Checking…':'Refresh status ↻'}</button></div>
      {job?.status==='error'&&<div className="error-box">{job.error}</div>}
      {!!job?.report?.errors?.length&&<details className="error-box">
        <summary>Indexing errors ({job.report.errors.length})</summary>
        <ul>{job.report.errors.map((message:string,index:number)=><li key={index}>{message}</li>)}</ul>
      </details>}
      <div className="index-actions"><button className="button primary" disabled={busy} onClick={()=>run('refresh')}>{busy?'Indexing…':'Refresh changed files'}</button><button className="button secondary" disabled={busy} onClick={()=>run('retry')}>Retry unindexed files</button><button className="button secondary" disabled={busy} onClick={()=>run('rebuild')}>Rebuild full index</button></div>
      <small className="fine-print">Gosu chunks are embedded in small batches with a longer local-model timeout to avoid the previous timeout.</small>
    </div>

    <div className="panel">
      <div className="panel-title"><div><h2>Ollama models</h2><p>Installed local models and runtime status.</p></div><button className="text-button" onClick={refreshModels}>Refresh status ↻</button></div>
      <div className="model-status-list">{models&&Object.entries(models.models||{}).map(([key,value]:any)=>{const installed=(models.installed||[]).some((name:string)=>name===value||name===`${value}:latest`||name.split(':')[0]===String(value).split(':')[0]);return <div key={key}><span className={'dot '+(installed?'green':'')}/><b>{value}</b><small>{installed?'Installed':'Not found'}</small></div>})}</div>
      {models?.running&&<pre className="ps-output">{models.running}</pre>}
    </div>
  </>;
}
