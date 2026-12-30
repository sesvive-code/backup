import React,{useEffect,useMemo,useRef,useState} from 'react';
import RatebookAnswers,{type Answer,type Turn,updateTurn} from './RatebookAnswers';
import './rate-insights.css';

type Book={book_id:string;name:string;code:string;edition:number;status:string;effective?:string;source_file:string;synthetic?:boolean};
type Dataset={dataset_id:string;name:string;path:string;revision:string;synthetic:boolean;books:Book[]};
type Table={code:string;name:string;row_count:number;inherited:boolean;dimensions:string[];factors:string[]};
type Reference={code:string;name:string;row_count:number;inherited:boolean;resolved:boolean};
type Routine={code:string;name:string;step_count:number;steps:string[];references:Reference[]};
type Detail={dataset_id:string;revision:string;book:Book;tables:Table[];routines:Routine[];unresolved_references:string[];tables_with_inherited_rows:number;resolved_rows:number};
type AnswerEvent={phase?:string;answer?:Answer;error?:string};
type IndexStatus={files:number;chunks:number;reindex_recommended?:boolean;stale_files?:number;checked_at?:number};
const historyKey='rating-desk.ratebook-questions';

async function api<T>(path:string,signal?:AbortSignal,init?:RequestInit):Promise<T>{
  const response=await fetch('/api'+path,{...init,signal});
  if(!response.ok){let message=await response.text();try{message=JSON.parse(message).detail||message}catch{}throw Error(message)}
  return response.json();
}
const number=(value:number)=>Number(value||0).toLocaleString();

async function askRatebook(body:object,signal:AbortSignal,onPhase:(phase:string)=>void):Promise<Answer>{
  const response=await fetch('/api/insights/ask?stream=true',{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal
  });
  if(!response.ok||!response.body)throw Error('Could not start the ratebook request.');
  const reader=response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer='';
  try{
    for(;;){
      const {value,done}=await reader.read();
      if(done)break;
      buffer+=value;
      let boundary=buffer.indexOf('\n\n');
      while(boundary!==-1){
        const line=buffer.slice(0,boundary);
        buffer=buffer.slice(boundary+2);
        if(line.startsWith('data: ')){
          const event:AnswerEvent=JSON.parse(line.slice(6));
          if(event.phase)onPhase(event.phase);
          if(event.error)throw Error(event.error);
          if(event.answer)return event.answer;
        }
        boundary=buffer.indexOf('\n\n');
      }
    }
  }finally{await reader.cancel().catch(()=>{})}
  throw Error('The ratebook request ended before an answer arrived.');
}

export default function RateInsights({toast,onAsk}:{toast:(message:string)=>void;onAsk:()=>void}){
  const [datasets,setDatasets]=useState<Dataset[]>([]);const [datasetId,setDatasetId]=useState('');const [bookId,setBookId]=useState('');
  const [catalogBusy,setCatalogBusy]=useState(true);const [catalogError,setCatalogError]=useState('');const [catalogRevision,setCatalogRevision]=useState('');
  const [detail,setDetail]=useState<Detail|null>(null);const [detailBusy,setDetailBusy]=useState(false);const [detailError,setDetailError]=useState('');
  const [index,setIndex]=useState<IndexStatus|null>(null);const [indexBusy,setIndexBusy]=useState(false);const [indexError,setIndexError]=useState('');
  const [routineCode,setRoutineCode]=useState('');const [question,setQuestion]=useState('');
  const [histories,setHistories]=useState<Record<string,Turn[]>>(()=>{
    try{return JSON.parse(sessionStorage.getItem(historyKey)||'{}')||{}}catch{return {}}
  });
  const [activeId,setActiveId]=useState<string>();const [phase,setPhase]=useState('');
  const catalogRequest=useRef<AbortController|null>(null);const detailRequest=useRef<AbortController|null>(null);const indexRequest=useRef<AbortController|null>(null);
  const answerRequest=useRef<{controller:AbortController;id:string;scope:string}|null>(null);
  const scope=datasetId+':'+bookId;
  const turns=histories[scope]||[];
  const answerBusy=!!activeId;
  const selectedDataset=useMemo(()=>datasets.find(item=>item.dataset_id===datasetId),[datasets,datasetId]);
  const selectedBook=useMemo(()=>selectedDataset?.books.find(item=>item.book_id===bookId),[selectedDataset,bookId]);
  const selectedRoutine=useMemo(()=>detail?.routines.find(item=>item.code===routineCode)||detail?.routines[0],[detail,routineCode]);

  const loadCatalog=async(force=false)=>{
    catalogRequest.current?.abort();const controller=new AbortController();catalogRequest.current=controller;setCatalogBusy(true);setCatalogError('');
    try{const result=await api<{datasets:Dataset[]}>(`/insights/catalog${force?'?force=true':''}`,controller.signal);setDatasets(result.datasets||[]);setCatalogRevision((result.datasets||[]).map(d=>`${d.dataset_id}:${d.revision}`).join('|'));
      if(!result.datasets?.length){setDatasetId('');setBookId('');setDetail(null)}
      else{const current=result.datasets.find(d=>d.dataset_id===datasetId)||result.datasets[0];setDatasetId(current.dataset_id);if(!current.books.some(b=>b.book_id===bookId))setBookId(current.books[0]?.book_id||'')}
    }catch(error:any){if(error.name!=='AbortError')setCatalogError(error.message)}finally{if(!controller.signal.aborted)setCatalogBusy(false)}
  };
  const loadIndex=async(scan=false)=>{
    indexRequest.current?.abort();const controller=new AbortController();indexRequest.current=controller;setIndexBusy(true);setIndexError('');
    const timeout=AbortSignal.timeout(scan?180_000:15_000);
    try{
      const status=await api<IndexStatus>(`/insights/index-status?scan=${scan}`,AbortSignal.any([controller.signal,timeout]));
      if(!controller.signal.aborted)setIndex(status);
    }catch(error:any){
      if(!controller.signal.aborted)setIndexError(timeout.aborted?'Index status request timed out.':error.message);
    }finally{if(!controller.signal.aborted)setIndexBusy(false)}
  };
  useEffect(()=>{loadCatalog();loadIndex();return()=>{catalogRequest.current?.abort();detailRequest.current?.abort();answerRequest.current?.controller.abort();indexRequest.current?.abort()}},[]);
  useEffect(()=>{
    try{sessionStorage.setItem(historyKey,JSON.stringify(histories))}catch{}
  },[histories]);
  useEffect(()=>{
    setDetail(null);setDetailError('');setRoutineCode('');
    answerRequest.current?.controller.abort();answerRequest.current=null;setActiveId(undefined);
    if(!datasetId||!bookId)return;
    detailRequest.current?.abort();const controller=new AbortController();detailRequest.current=controller;setDetailBusy(true);
    api<Detail>(`/insights/book?dataset_id=${encodeURIComponent(datasetId)}&book_id=${encodeURIComponent(bookId)}&revision=${encodeURIComponent(selectedDataset?.revision||'')}`,controller.signal)
      .then(result=>{setDetail(result);setRoutineCode(result.routines[0]?.code||'')})
      .catch(error=>{if(error.name!=='AbortError'){if(error.message.includes('Catalog revision changed'))loadCatalog(true);else setDetailError(error.message)}})
      .finally(()=>{if(!controller.signal.aborted)setDetailBusy(false)});
    return()=>controller.abort();
  },[datasetId,bookId,catalogRevision,selectedDataset?.revision]);
  const retryDetail=()=>{loadCatalog(true)};
  const chooseDataset=(id:string)=>{setDatasetId(id);const dataset=datasets.find(item=>item.dataset_id===id);setBookId(dataset?.books[0]?.book_id||'')};
  const submitQuestion=async(value=question)=>{
    const submitted=value.trim();
    if(!submitted||!datasetId||!bookId||answerRequest.current)return;
    const id=crypto.randomUUID(),controller=new AbortController();
    answerRequest.current={id,scope,controller};
    setActiveId(id);setPhase('Loading selected ratebook');setQuestion('');
    setHistories(previous=>({...previous,[scope]:[...(previous[scope]||[]),{id,question:submitted}]}));
    const history=turns.filter(turn=>turn.answer).slice(-5).map(turn=>({role:'user',content:turn.question}));
    try{
      const answer=await askRatebook({dataset_id:datasetId,book_id:bookId,routine_code:selectedRoutine?.code,
        question:submitted,history},controller.signal,setPhase);
      if(!controller.signal.aborted)setHistories(previous=>({...previous,[scope]:updateTurn(previous[scope],id,{answer})}));
    }catch(error:any){
      if(!controller.signal.aborted)setHistories(previous=>({...previous,[scope]:updateTurn(previous[scope],id,{error:error.message})}));
    }finally{
      if(answerRequest.current?.id===id){answerRequest.current=null;setActiveId(undefined)}
    }
  };
  const cancelAnswer=()=>{
    const request=answerRequest.current;
    if(!request)return;
    request.controller.abort();answerRequest.current=null;setActiveId(undefined);
    setHistories(previous=>({...previous,[request.scope]:updateTurn(previous[request.scope],request.id,{error:'Request cancelled.'})}));
  };
  const chartTables=[...(detail?.tables||[])].sort((a,b)=>b.row_count-a.row_count).slice(0,6);const maxRows=Math.max(1,...chartTables.map(item=>item.row_count));
  const unresolved=detail?.unresolved_references||[];
  const indexChecked=index?.checked_at?new Date(index.checked_at*1000).toLocaleTimeString():'';

  return <>
    <div className="page-heading"><div><div className="eyebrow">RATE INTELLIGENCE</div><h1>Ratebook intelligence</h1><p>Inspect rating data, trace exported dependencies, and ask questions grounded in source evidence.</p></div><div className="ri-heading-actions"><button className="button secondary" onClick={onAsk}>Open general chat</button><button className="button secondary" onClick={()=>loadCatalog(true)} disabled={catalogBusy}>{catalogBusy?'Loading catalog…':'Refresh catalog ↻'}</button></div></div>
    {catalogError&&<div className="ri-alert" role="alert"><span>{catalogError}</span><button className="button secondary" onClick={()=>loadCatalog()}>Retry</button></div>}
    {catalogBusy&&!datasets.length?<div className="ri-state" role="status">Loading ratebook catalog…</div>:!datasets.length?<div className="ri-state">No ratebook datasets found. Check the configured ratebook source folders.</div>:<>
      <section className="ri-selection panel" aria-label="Selected ratebook">
        <div className="ri-selectors"><label>DATASET<select value={datasetId} onChange={event=>chooseDataset(event.target.value)}>{datasets.map(item=><option key={item.dataset_id} value={item.dataset_id}>{item.name}</option>)}</select></label><label>RATEBOOK<select value={bookId} onChange={event=>setBookId(event.target.value)}>{(selectedDataset?.books||[]).map(item=><option key={item.book_id} value={item.book_id}>{item.name||item.code} · {item.code} · Ed. {item.edition}</option>)}</select></label></div>
        {!selectedDataset?.books?.length&&<div className="ri-state">This dataset has no usable ratebooks.</div>}
        {selectedBook&&<div className="ri-book-heading"><div><span className="pill">{selectedBook.synthetic||selectedDataset?.synthetic?'SYNTHETIC DATA':'LOCAL EXPORT'}</span><h2>{selectedBook.name||selectedBook.code}</h2><p>{selectedBook.code} · {selectedBook.source_file}</p></div><div className="ri-book-facts"><span><small>STATUS</small><b>{selectedBook.status||'Not specified'}</b></span><span><small>EDITION</small><b>{selectedBook.edition??'—'}</b></span><span><small>EFFECTIVE</small><b>{selectedBook.effective||'Not specified'}</b></span></div></div>}
      </section>
      <section className="panel ri-index" aria-labelledby="ri-index-title">
        <div className="ri-section-title">
          <div><div className="eyebrow">SEARCH INDEX</div><h2 id="ri-index-title">Index status</h2></div>
          <button className="text-button" onClick={()=>loadIndex(true)} disabled={indexBusy||!index}>Check source changes ↻</button>
        </div>
        {index&&<div className="ri-index-stats">
          <span><b>{number(index.files)}</b> indexed files</span><span><b>{number(index.chunks)}</b> chunks</span>
          {indexChecked&&<><span className={index.reindex_recommended?'ri-warn':''}>{index.reindex_recommended?'Reindex recommended':'Index current'}</span>
            <small>Last checked {indexChecked}{index.stale_files?` · ${number(index.stale_files)} changed or new files`:''}</small></>}
        </div>}
        {indexBusy&&<div className="ri-muted" role="status">{index?'Scanning source folders for changes…':'Loading index counts…'}</div>}
        {!indexBusy&&!indexError&&index&&!indexChecked&&<p className="ri-muted">Check source changes to see whether any files need indexing.</p>}
        {indexError&&<div className="ri-alert" role="alert"><span>{indexError}</span><button className="text-button" onClick={()=>loadIndex(!!index)}>Retry</button></div>}
      </section>
      {detailError&&<div className="ri-alert" role="alert"><span>{detailError}</span><button className="button secondary" onClick={retryDetail}>Retry</button></div>}
      {detailBusy?<div className="ri-state" role="status">Loading selected book’s tables and routines…</div>:detail&&<>
        <section className="ri-metrics" aria-label="Selected ratebook metrics"><Metric label="RESOLVED RATE TABLES" value={number(detail.tables.length)}/><Metric label="RESOLVED ROWS" value={number(detail.resolved_rows)} note="Direct and inherited table rows"/><Metric label="EXPORTED ROUTINES" value={number(detail.routines.length)}/><Metric label="UNRESOLVED REFERENCES" value={number(unresolved.length)} note="Review items, not confirmed data errors"/><Metric label="TABLES WITH INHERITED ROWS" value={number(detail.tables_with_inherited_rows)}/></section>
        <div className="ri-two-col">
          <section className="panel" id="rate-routines"><div className="ri-section-title"><div><div className="eyebrow">EXPORTED DEPENDENCIES</div><h2>From data to routine</h2></div><a href="#routine-details" className="ri-link">Open Rate Routines ↗</a></div>
            <label className="ri-routine-select" id="routine-details">EXPORTED RATING ROUTINE<select value={selectedRoutine?.code||''} onChange={event=>setRoutineCode(event.target.value)}>{detail.routines.map(item=><option key={item.code} value={item.code}>{item.name} · {item.code}</option>)}</select></label>
            {selectedRoutine?<><div className="ri-routine-facts"><b>{selectedRoutine.name}</b><span>{selectedRoutine.code}</span><span>{number(selectedRoutine.step_count)} exported steps</span></div><div className="ri-reference-list">{selectedRoutine.references.length?selectedRoutine.references.slice(0,5).map(ref=><ReferenceRow ref={ref} key={ref.code}/>):<div className="ri-muted">No exported table references for this routine.</div>}</div>{selectedRoutine.references.length>5&&<details className="ri-steps"><summary>{number(selectedRoutine.references.length-5)} additional references in routine details</summary><div className="ri-reference-list">{selectedRoutine.references.slice(5).map(ref=><ReferenceRow ref={ref} key={ref.code}/>)}</div></details>}<details className="ri-steps"><summary>View exported steps ({number(selectedRoutine.step_count)})</summary><ol>{selectedRoutine.steps.map((step,index)=><li key={index}><code>{step}</code></li>)}</ol></details></>:<div className="ri-muted">No exported routines are available in this book.</div>}
            <p className="ri-disclaimer">Links shown are exported references only; they do not verify execution order or rating results.</p>
          </section>
          <section className="panel" id="rate-tables"><div className="ri-section-title"><div><div className="eyebrow">TABLE SIZE</div><h2>Rate table distribution</h2></div><a href="#all-rate-tables" className="ri-link">Inspect all Rate Tables ↗</a></div><p className="ri-muted">Six resolved tables with the most rows. Counts include inherited source rows.</p>
            {chartTables.length?<div className="ri-bars" role="img" aria-label="Top six rate tables by resolved row count">{chartTables.map(table=><div className="ri-bar-row" key={table.code}><div className="ri-bar-label" title={`${table.name} (${table.code})`}>{table.name||table.code}<small>{table.code}</small></div><div className="ri-bar-track"><div style={{width:`${Math.max(2,table.row_count/maxRows*100)}%`}}/></div><b>{number(table.row_count)}</b></div>)}</div>:<div className="ri-muted">No resolved tables found in this book.</div>}
            <details className="ri-steps" id="all-rate-tables"><summary>Browse all resolved tables ({number(detail.tables.length)})</summary><div className="ri-reference-list">{detail.tables.map(table=><div className="ri-reference" key={table.code}><span className="ri-check">●</span><div><b>{table.name}</b><small>{table.code} · {number(table.row_count)} rows{table.inherited?' · inherited rows':''} · dimensions: {table.dimensions.join(', ')||'none'} · factors: {table.factors.join(', ')||'none'}</small></div></div>)}</div></details>
          </section>
        </div>
        {unresolved.length>0&&<section className="panel ri-unresolved"><div className="ri-section-title"><div><div className="eyebrow">REVIEW ITEMS</div><h2>Unresolved routine references</h2></div><span className="ri-tag missing">{number(unresolved.length)} distinct codes</span></div><p>These codes are referenced by exported routines but were not found among this selected book’s resolved tables. Their contents are unknown.</p><div className="ri-code-list">{unresolved.map(code=><code key={code}>{code}</code>)}</div></section>}
        <section className="panel ri-ask"><div className="ri-section-title"><div><div className="eyebrow">SOURCE-BACKED AI</div><h2>Ask about this ratebook</h2><p>Questions and evidence are scoped to {selectedBook?.name||selectedBook?.code}.</p></div></div><div className="ri-prompts">{['Book briefing','Trace dependencies','Review references'].map((prompt,index)=><button key={prompt} disabled={answerBusy} onClick={()=>submitQuestion(['Summarize the rating structure, main tables, and calculation routines using selected sources.','Explain how routines use rate tables, cite evidence, and distinguish references from verified calculations.','Identify unresolved routine table references supported by evidence, without inferring missing data.'][index])}>{prompt}</button>)}</div>
          <label className="ri-question-label">YOUR QUESTION<textarea value={question} onChange={event=>setQuestion(event.target.value)} onKeyDown={event=>{if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();submitQuestion()}}} placeholder="Ask about a table, routine, factor, or relationship in this book…" rows={3}/></label><div className="ri-ask-actions"><small>Enter to send · Shift + Enter for a new line · verify explanations against cited sources.</small>{answerBusy&&<button className="button secondary" onClick={cancelAnswer}>Cancel</button>}<button className="button primary" disabled={answerBusy||!question.trim()} onClick={()=>submitQuestion()}>{answerBusy?'Thinking…':'Ask question ↑'}</button></div>
          <RatebookAnswers turns={turns} activeId={activeId} phase={phase} onRetry={submitQuestion}/>
        </section>
      </>}
      {!!selectedDataset?.synthetic&&<p className="ri-muted">This dataset is marked as synthetic by the source catalog.</p>}
    </>}
  </>;
}

function Metric({label,value,note}:{label:string;value:string;note?:string}){return <div className="insight-metric"><span>{label}</span><b>{value}</b>{note&&<small>{note}</small>}</div>}
function ReferenceRow({ref}:{ref:Reference}){return <div className="ri-reference"><span className={ref.resolved?'ri-check':'ri-missing'}>{ref.resolved?'●':'!'}</span><div><b>{ref.name||'Unresolved table reference'}</b><small>{ref.code}{ref.resolved?` · ${number(ref.row_count)} rows${ref.inherited?' · inherited':''}`:''}</small></div><span className={'ri-tag '+(ref.resolved?'':'missing')}>{ref.resolved?(ref.inherited?'INHERITED':'RESOLVED'):'UNRESOLVED'}</span></div>}
