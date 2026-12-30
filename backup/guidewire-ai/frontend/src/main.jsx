import {useEffect, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {Dashboard,Compare,Conversation,RatingInvestigation} from './workspace';
import AiBadge from './AiBadge';
import RateBookSync from './RateBookSync';
import ChangeImpact from './ChangeImpact';
import {IndexedSources,SyncReview} from './DeskSections';
import ExplorerDesk from './ExplorerDesk';
import './style.css';

const sections = [
 ['Ingestion','Sources & Indexing','▤'],['Ratebook Explorer','Ratebook Explorer','▦'],
 ['Routine Analysis','Routine Analysis','⌘'],['Compare','Compare & Map','⇄'],
 ['Validate & Sync','Validate & Sync','✓'],['Rate Book Sync','Rate Book Sync','⇄','/ratebook-sync/'],
 ['Sync History','Sync History','◷'],['AI Chat','AI Chat','✦'],
];
const tools = ['Rate Table Dashboard','Rate Books', 'XML & PCF', 'Gosu & Java', 'Documents', 'Dependencies', 'Impact', 'History'];
const examples = ['How many Rate Tables exist?', 'Find all Texas Rate Tables', 'Explain Rate Book matching', 'Which Gosu class calculates premium?'];
const factKinds = ['book','table','routine','factor','scale','definition','parameter','product','policy_line','coverage'];
const pageTitles = {
 'AI Chat':'AI Chat','Rate Table Dashboard':'Ratebook Explorer',Compare:'Compare & Map',
 Assistant: 'Ask about PolicyCenter', 'Rate Books': 'Rate Book Explorer', 'XML & PCF':'XML & PCF Explorer',
 'Gosu & Java':'Source Code Explorer', Documents:'Documentation Search', Dependencies:'Dependency Explorer',
 Impact:'Impact Analysis', Ingestion:'Sources & Indexing', History:'Search History',
 'Validate & Sync':'Validate & Sync','Sync History':'Sync History',
};

async function request(path, body) {
 const response = await fetch('/api' + path, body ? {
   method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
 } : {});
 let data;
 try {
   data = await response.json();
 } catch {
   throw new Error(response.ok?'The server returned an unreadable response.':'The server returned an error (HTTP '+response.status+'). Check the Uvicorn terminal for details.');
 }
 if (!response.ok) {
   if (path==='/chat' && body?.book_id && Array.isArray(data.detail) &&
       data.detail.some(item=>item.type==='extra_forbidden' && item.loc?.at(-1)==='book_id')) {
     throw new Error('This Uvicorn session predates Rate Book chat. Restart Uvicorn in PowerShell, then retry your question.');
   }
   const validation=Array.isArray(data.detail)?data.detail.map(item=>item.msg).filter(Boolean).join(' '):'';
   throw new Error(typeof data.detail==='string'?data.detail:validation||'Review the submitted values.');
 }
 return data;
}

function Snippet({text}) {
 const pieces = text.split(/("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|<\/?[\w:.-]+|\b(?:class|interface|extends|implements|function|return|uses|import|public|private|if|else|var|new|true|false|null)\b)/g);
 return <pre><code>{pieces.map((piece,i)=>i%2?<b key={i}>{piece}</b>:piece)}</code></pre>;
}
function Evidence({sources,onAsk}) {
 if(!sources.length)return onAsk?<p className="muted">No source excerpts found.</p>:null;
 const excerpts=sources.map((source, index) =>
   <details key={index}><summary>{source.id?.startsWith?.('S') && <strong>[{source.id}] </strong>}
     {source.project}/{source.path} · {source.location}{source.symbol && <small> · {source.symbol}</small>}
   </summary><Snippet text={source.text}/>
   {!!source.file_id&&!!source.line&&<OriginalLines fileId={source.file_id} line={source.line}/>}
   {onAsk&&<button type="button" onClick={()=>onAsk(source)}>Explain this source <AiBadge/></button>}
   </details>);
 if(onAsk)return <section><h3>Supporting evidence</h3>{excerpts}</section>;
 return <details className="answer-evidence">
   <summary>Supporting evidence ({sources.length})</summary>
   <div className="answer-evidence-sources">{excerpts}</div>
 </details>;
}
function OriginalLines({fileId,line}) {
 const [source,setSource]=useState(null);
 const [error,setError]=useState('');
 return <div className="actions"><button type="button" onClick={async()=>{
   if(source){setSource(null);return;}
   setError('');
   try {setSource(await request('/sources/'+fileId+'/lines?line='+line));}
   catch(error){setError(error.message);}
 }}>{source?'Hide original lines':'View original lines'}</button>
 {error&&<p role="alert">{error}</p>}
 {source&&<div className="original"><p className="source">Lines {source.start}–{source.end}</p><Snippet text={source.text}/></div>}</div>;
}
function Facts({items, onCompare, onAskBook}) {
 return items.map(item=><details key={item.id}><summary><strong>{item.name}</strong>
   <small> · {item.kind}{item.edition && ' · Edition ' + item.edition}</small></summary>
   <p className="source">{item.project}/{item.path} · {item.location}{item.line ? ' · line '+item.line : ''}</p>
   <p>{[item.jurisdiction,item.product,item.effective,item.status].filter(Boolean).join(' · ')}</p>
   {onCompare&&item.kind==='book'&&<button type="button" onClick={()=>onCompare(item)}>Select for comparison</button>}
   {onAskBook&&item.kind==='book'&&<button type="button" onClick={()=>onAskBook(item)}>Ask about this book <AiBadge/></button>}
   {onCompare&&item.kind==='book'&&<RateBookSync bookId={item.id} request={request}/>}
   {!!item.file_id&&!!item.line&&<OriginalLines fileId={item.file_id} line={item.line}/>}
   <Snippet text={JSON.stringify(item.attrs,null,2)}/>
 </details>);
}
function Graph({data}) {
 return <><h3>Related components</h3><Facts items={data.matches}/>
   {data.edges.map(edge=><article className="edge" key={edge.id}>
     <strong>{edge.relation.replaceAll('_',' ')} · {edge.target}</strong>
     <span className="chip">{edge.resolution.replaceAll('_',' ')}</span>
     <p className="source">{edge.project}/{edge.path} · {edge.location}{edge.line ? ' · line '+edge.line : ''}</p>
   </article>)}
   {!data.edges.length && <p>No recorded dependencies matched this identifier.</p>}
   {data.truncated && <p>Showing the bounded trace. Narrow the target for specific paths.</p>}</>;
}

const ESTIMATE_WINDOW_MS = 120000;
const MIN_ESTIMATE_MS = 20000;

function App() {
 const [page,setPage]=useState('Ratebook Explorer');
 const [compareInitial,setCompareInitial]=useState(null);
 const [routineInitial,setRoutineInitial]=useState(null);
 const mainScroll=useRef(null);
 useEffect(()=>{mainScroll.current.scrollTop=0;},[page]);
 const [compareMode,setCompareMode]=useState('impact');
 const [query,setQuery]=useState('');
 const [target,setTarget]=useState('');
 const [sourceProject,setSourceProject]=useState('');
 const [chatBook,setChatBook]=useState(null);
 const [kind,setKind]=useState('book');
 const [jurisdiction,setJurisdiction]=useState('');
 const [product,setProduct]=useState('');
 const [group,setGroup]=useState('');
 const [date,setDate]=useState('');
 const [edition,setEdition]=useState('');
 const [extension,setExtension]=useState('');
 const [result,setResult]=useState(null);
 const [queue,setQueue]=useState(null);
 const [embeddingSamples,setEmbeddingSamples]=useState([]);
 const [failures,setFailures]=useState([]);
 const [history,setHistory]=useState([]);
 const [selectedBooks,setSelectedBooks]=useState([]);
 const [comparison,setComparison]=useState(null);
 const [busy,setBusy]=useState(false);
 const [structured,setStructured]=useState(false);
 const [error,setError]=useState('');
 const active=['queued','running'].includes(queue?.job?.state);
 const embeddingTarget=queue?.embedding_target_chunks ?? queue?.chunks;
 const embeddingPercent=embeddingTarget ? ((queue.embedded_chunks / embeddingTarget) * 100).toFixed(1) : null;
 const estimating=queue?.job?.state==='running'&&queue.job.stage==='embedding'&&!queue.job.retry&&
   queue.embedded_chunks<embeddingTarget;
 const job=queue?.job;
 const finished=['completed','completed_with_errors'].includes(job?.state);
 const embedding=job?.state==='running'&&job.stage==='embedding';
 const measuringEmbeddings=embedding&&!job.retry&&embeddingTarget>queue.embedded_chunks;
 const progressTitle=job?.state==='queued'?'Waiting for indexing worker':embedding?'Embedding text chunks':
   active?'Scanning and parsing files':finished?(job.state==='completed'?'Indexing complete':'Indexing finished with issues'):
   job?'Indexing stopped':'No indexing job yet';
 const progressCount=measuringEmbeddings
   ? `${queue.embedded_chunks.toLocaleString()} / ${embeddingTarget.toLocaleString()} chunks · ${embeddingPercent}%`
   : embedding?`${job.embedded.toLocaleString()} chunks embedded in this job`
   : job&&job.state!=='queued'?`${job.processed.toLocaleString()} files checked`:'';
 const progressValue=measuringEmbeddings?queue.embedded_chunks:finished?1:active?undefined:0;
 const progressMax=measuringEmbeddings?embeddingTarget:1;
 const firstSample=embeddingSamples[0], lastSample=embeddingSamples.at(-1);
 let embeddingEstimate='Measuring recent progress…';
 if(estimating&&firstSample&&lastSample?.job===queue.job.id&&lastSample.total===embeddingTarget){
   const elapsed=lastSample.time-firstSample.time;
   const completed=lastSample.count-firstSample.count;
   if(elapsed>=MIN_ESTIMATE_MS&&completed>0){
     const minutes=Math.ceil((embeddingTarget-queue.embedded_chunks)*elapsed/completed/60000);
     const hours=Math.floor(minutes/60);
     embeddingEstimate=hours
       ?`About ${hours} h ${minutes%60} min remaining`
       :`About ${minutes} min remaining`;
   }
 }

 useEffect(()=>{
   let mounted=true;
   async function refresh() {
     try {
       const status=await request('/ingestion/status');
       if(mounted){
         setQueue(status);
         const sample={job:status.job?.id,total:status.embedding_target_chunks ?? status.chunks,
           count:status.embedded_chunks,time:performance.now()};
         setEmbeddingSamples(previous=>{
           if(status.job?.state!=='running'||status.job.stage!=='embedding'||status.job.retry)return [];
           const last=previous.at(-1);
           if(!last||last.job!==sample.job||last.total!==sample.total||sample.count<last.count)return [sample];
           return [...previous.filter(point=>sample.time-point.time<=ESTIMATE_WINDOW_MS),sample];
         });
       }
       if(page==='Ingestion'){
         const files=await request('/ingestion/failed-files');
         if(mounted)setFailures(files.items);
       }
     } catch(error) {if(mounted && page==='Ingestion')setError(error.message);}
   }
   void refresh();
   if(page==='History')request('/search/history').then(history=>{if(mounted)setHistory(history.items);})
    .catch(error=>{if(mounted)setError(error.message);});
   const timer=setInterval(refresh,page==='Ingestion'?2500:10000);
   return ()=>{mounted=false;clearInterval(timer);};
 },[page]);

 function navigate(next, previous=''){
   setCompareInitial(null);
   setRoutineInitial(null);
   if(next==='Compare')setCompareMode('impact');
   setPage(next);setQuery(previous);setResult(null);setError('');setTarget('');setExtension('');
   setSelectedBooks([]);setComparison(null);setChatBook(null);setSourceProject('');
 }

 function askSource(question, identifier='', book=null, project=''){
   navigate('AI Chat',question);
   setTarget(identifier.slice(0,500));
   setChatBook(book);
   setSourceProject(project);
 }

 async function run(action){
   setBusy(true);setError('');
   try {await action();} catch(error){setError(error.message);}
   finally{setBusy(false);}
 }

 async function submit(text=query,offset=0){
   await run(async()=>{
     if(page==='Assistant')setResult(await request('/chat',{question:text,...(target && {target})}));
     else if(page==='Rate Books'){
       setResult(await request('/ratebooks/query',{kind, ...(text&&{name:text}), ...(jurisdiction&&{jurisdiction}),
          ...(product&&{product}), ...(date&&{date}), ...(edition&&{edition}), ...(group&&{group}), limit:25,offset}));
     } else if(page==='Dependencies'||page==='Impact'){
       const data=await request(page==='Impact'?'/impact/analyze':'/relationships/trace',{target:text,depth:4});
       setResult({...data,searchContext:text});
     } else{
       const kinds={'XML & PCF':'xml','Gosu & Java':'code',Documents:'document'};
       const data=await request('/search',{query:text,kind:kinds[page],...(extension&&{extension})});
       if(page==='Gosu & Java'){
         data.symbols=(await request('/code/symbols?name='+encodeURIComponent(text))).items;
       }
       setResult({...data,searchContext:text});
     }
   });
 }

 function results() {
   if(!result)return null;
   if(page==='Assistant')return <article className="panel answer">
     <div className="result-meta"><span className="chip">{result.status.replaceAll('_',' ')}</span><span>{result.model}</span></div>
     <h2>Direct answer</h2><p className="prose">{result.answer}</p>
     {result.explanation&&<><h3>Technical explanation</h3><p className="prose">{result.explanation}</p></>}
     {result.inventory&&<Facts items={result.inventory.items}/>}
     {!!result.sources?.length&&<Evidence sources={result.sources}/>}
     {!!result.relationships?.edges?.length&&<Graph data={result.relationships}/>}
     <h3>Confidence and limitations</h3><p>{result.limitations}</p>
     {!result.coverage.structured_scan_complete&&<p className="muted">The configured source scan is incomplete.</p>}
     {result.notices?.map(notice=><p className="muted" key={notice}>{notice}</p>)}
   </article>;
   if(page==='Rate Books')return <article className="panel">
     <h2>{result.total.toLocaleString()} indexed records</h2>
     {!result.coverage.structured_scan_complete&&<p className="muted">The configured source scan is incomplete.</p>}
     {result.groups.map(item=><p key={item.value}>{item.value||'Unspecified'} · {item.count}</p>)}
     <Facts items={result.items} onAskBook={book=>askSource('Explain the rating logic in this Rate Book.','',book)} onCompare={book=>{
       setComparison(null);
       setSelectedBooks(items=>items.some(item=>item.id===book.id)?items:items.length===2?[items[1],book]:[...items,book]);
     }}/>
     {!!selectedBooks.length&&<section>
       <h3>Compare editions</h3>
       {selectedBooks.map(book=><p key={book.id}>{book.name} · Edition {book.edition}</p>)}
       <div className="actions"><button disabled={busy||selectedBooks.length!==2} onClick={()=>run(async()=>{
         setComparison(await request('/ratebooks/compare',{left:selectedBooks[0].id,right:selectedBooks[1].id}));
       })}>Compare selected books</button><button onClick={()=>{setSelectedBooks([]);setComparison(null);}}>Clear selection</button></div>
       {comparison&&<div>{[['Added','added'],['Removed','removed'],['Metadata changed','metadata_changed']].map(([label,key])=>
         <details key={key}><summary>{label} · {comparison[key].length}</summary>
           {comparison[key].map(([kind,name])=><p key={kind+name}>{name} · {kind}</p>)}
         </details>)}<p className="muted">{comparison.scope}</p>
         <details><summary>Explain changes <AiBadge/></summary><RatingInvestigation request={request}
           Evidence={Evidence} title="Ask about these editions" path="/rating/compare/ask"
           scope={{kind:'books',left:comparison.left.id,right:comparison.right.id}}
           initialQuestion="Summarize the main differences between these Rate Book editions."/></details>
       </div>}
     </section>}
     <div className="actions"><button disabled={busy || result.offset===0} onClick={()=>submit(query,result.offset-result.limit)}>Previous</button>
       <button disabled={busy || result.offset+result.limit>=result.total} onClick={()=>submit(query,result.offset+result.limit)}>Next</button></div>
   </article>;
   if(result.edges)return <article className="panel"><Graph data={result}/>
     <button type="button" onClick={()=>askSource(page==='Impact'
       ?'Explain the potential impact of changing '+JSON.stringify(result.searchContext)+'. Use the indexed impact evidence.'
       :'Explain how '+JSON.stringify(result.searchContext)+' connects to the other components. Use the indexed source evidence.',result.searchContext)}>
       Explain {page==='Impact'?'impact':'dependencies'} <AiBadge/>
     </button></article>;
   return <article className="panel">{!!result.symbols?.length&&<><h3>Exact symbols</h3><Facts items={result.symbols}/></>}
     <Evidence sources={result.sources} onAsk={source=>askSource(
       'Explain '+(page==='Documents'?'the relevant guidance':page==='XML & PCF'?'the configuration':'the implementation')+
       ' in '+JSON.stringify(source.path)+' in relation to '+JSON.stringify(result.searchContext)+'.',source.path,null,source.project)}/>
     {result.notices.map(notice=><p className="muted" key={notice}>{notice}</p>)}
   </article>;
 }

 return <div className="shell rating-shell">
   <aside><div className="brand"><span className="mark" aria-hidden="true">RD</span><div><strong>Ratebook Desk</strong><small>Sesvive</small></div></div>
     <nav aria-label="Ratebook Desk">{sections.map(([item,label,icon,href])=>href?
       <a key={item} className="sync-nav" href={href}><span className="nav-icon" aria-hidden="true">{icon}</span>{label}</a>:
       <button key={item}
       aria-current={item===page?'page':undefined} disabled={busy} onClick={()=>navigate(item)}>
       <span className="nav-icon" aria-hidden="true">{icon}</span>
       {label}{item==='AI Chat'&&<AiBadge/>}</button>)}</nav>
     <details className="workspace-tools"><summary>Source tools</summary><nav aria-label="Source tools">{tools.map(item=>
       <button key={item} aria-current={item===page?'page':undefined} disabled={busy} onClick={()=>navigate(item)}>{item==='Rate Table Dashboard'?'Portfolio overview':item}</button>)}</nav></details>
     {active&&page!=='Ingestion'&&<button type="button" className="sidebar-indexing" disabled={busy} onClick={()=>navigate('Ingestion')}>
       <span>{progressTitle}</span>
       <progress aria-label="Indexing progress" max={progressMax} value={progressValue}/>
       {progressCount&&<small>{progressCount}</small>}
     </button>}
     <footer><span className="status-dot"/>Local PolicyCenter workspace</footer>
   </aside>
   <main ref={mainScroll}>{!['Rate Table Dashboard','Ratebook Explorer','Routine Analysis','Validate & Sync'].includes(page)&&<header className="desk-heading"><div><h1>{pageTitles[page]}{page==='AI Chat'&&<AiBadge/>}</h1></div>
     <span className="chip">{active?'Indexing sources':queue?.structured_scan_complete?'Source scan complete':'Local index'}</span></header>}
     {error&&<p className="notice" role="alert">{error}</p>}
     <div hidden={page!=='AI Chat'}>{chatBook&&<p>Selected Rate Book · {chatBook.name}</p>}
       <Conversation key={chatBook?.id||'workspace'} Evidence={Evidence} Facts={Facts} Graph={Graph}
         initial={page==='AI Chat'?query:''} sourceTarget={page==='AI Chat'?target:''}
         sourceProject={sourceProject} clearSource={()=>{setTarget('');setSourceProject('');}}
         bookId={chatBook?.id} scopeKey={chatBook?'book-'+chatBook.id:undefined}/></div>
     {['Ratebook Explorer','Routine Analysis'].includes(page)?<ExplorerDesk key={page} request={request} Evidence={Evidence}
       routines={page==='Routine Analysis'} initial={routineInitial}
       openRoutine={selection=>{navigate('Routine Analysis');setRoutineInitial(selection);}}
       compare={selection=>{navigate('Compare');setCompareInitial(selection);setCompareMode('editions');}}/>
     :page==='Rate Table Dashboard'?<Dashboard request={request} ingestion={queue}
       onIngestion={()=>navigate('Ingestion')} Evidence={Evidence} Facts={Facts} Graph={Graph}
       compare={selection=>{navigate('Compare');setCompareInitial(selection);setCompareMode('editions');}}/>
     :page==='Compare'?<>
       <div className="desk-tabs" role="group" aria-label="Compare mode">
         <button type="button" aria-pressed={compareMode==='impact'} onClick={()=>setCompareMode('impact')}>Change impact <AiBadge/></button>
         <button type="button" aria-pressed={compareMode==='editions'} onClick={()=>setCompareMode('editions')}>Compare exports</button>
       </div>
       {compareMode==='impact'?<ChangeImpact request={request} Evidence={Evidence}/>:<Compare request={request} initial={compareInitial} Evidence={Evidence}/>}
     </>
     :page==='Validate & Sync'?<SyncReview request={request} Evidence={Evidence}/>
     :page==='Sync History'?<SyncReview request={request} history onAsk={question=>navigate('AI Chat',question)}/>
     :page==='AI Chat'?null
     :page==='Ingestion'?<><div className="desk-toolstrip">
       <button type="button" className="primary ai-action" onClick={()=>navigate('AI Chat','Help me match indexed rating documents to ratebook editions. Use the product, jurisdiction and edition when available, and cite the evidence.')}>Match rating documents <AiBadge/></button>
     </div><section className="panel">
       <h2>Configured source index</h2>
       {queue&&<section className="indexing-progress" aria-label="Indexing progress">
         <div role="status"><strong>{progressTitle}</strong>{progressCount&&<span>{progressCount}</span>}</div>
         <progress aria-label="Indexing progress" max={progressMax} value={progressValue}/>
         {job?.state==='queued'&&<small>The separate ingestion worker will pick up this job.</small>}
         {job?.message&&<small>{job.message}</small>}
         {estimating&&<small>{embeddingEstimate}</small>}
       </section>}
       <label className="check"><input type="checkbox" checked={structured} onChange={event=>setStructured(event.target.checked)}/> Parse sources and build the SQL and text index only</label>
       <div className="actions">{[['Reindex','start'],['Retry failed files','retry-failed']].map(([label,route])=>
         <button key={route} disabled={busy||active} onClick={()=>run(async()=>{
           await request('/ingestion/'+route,{structured_only:structured});
           setQueue(await request('/ingestion/status'));
         })}>{label}{!structured&&<AiBadge/>}</button>)}</div>
       {queue&&<><div className="metrics">
         <div><strong>{(queue.files.parsed||0).toLocaleString()}</strong><span>Parsed files</span></div>
         <div><strong>{queue.chunks.toLocaleString()}</strong><span>Text chunks</span></div>
         <div><strong>{queue.embedded_chunks.toLocaleString()}</strong><span>Embedded chunks</span></div>
         <div><strong>{(queue.files.failed||0).toLocaleString()}</strong><span>Parse failures</span></div>
         <div><strong>{queue.duplicate_copies.toLocaleString()}</strong><span>Duplicate copies</span></div>
       </div>{embeddingPercent!==null&&!measuringEmbeddings&&<label>Embedding coverage <strong>{embeddingPercent}%</strong>
         <progress max={embeddingTarget} value={queue.embedded_chunks}/></label>}
       {!!queue.keyword_only_chunks&&<p className="muted">{queue.keyword_only_chunks.toLocaleString()} chunks available through keyword search.</p>}
       {queue.vector_failures>0&&<p>{queue.vector_failures} chunks require an embedding retry.</p>}</>}
       {!!failures.length&&<section><h3>Failed files</h3>{failures.map((file,index)=>
         <details key={index}><summary>{file.project}/{file.path}</summary><p>{file.stage} · {file.error}</p></details>)}</section>}
     </section><IndexedSources request={request} version={queue?.job?.state}/></>:page==='History'?<section className="panel">
       {history.length?history.map(item=><article className="edge" key={item.id}>
        <button onClick={()=>navigate('AI Chat',item.query)}>{item.query} <AiBadge/></button><p className="muted">{item.operation} · {item.created} UTC</p>
       </article>):<p>No searches recorded.</p>}
     </section>:<>
       {page==='Assistant'&&!result&&<div className="suggestions">{examples.map(example=>
         <button key={example} disabled={busy} onClick={()=>{setQuery(example);submit(example);}}>{example}</button>)}</div>}
       <form className="panel form" onSubmit={event=>{event.preventDefault();submit();}} aria-busy={busy}>
         <label>{page==='Assistant'?'Question':page==='Rate Books'?'Exact name (optional)':page==='Dependencies'||page==='Impact'?'Identifier or relative path':'Search terms'}
           <input value={query} maxLength={page==='Assistant'?4000:500} required={page!=='Rate Books'}
             onChange={event=>setQuery(event.target.value)}/></label>
         {page==='Assistant'&&<label>Referenced identifier or file (optional)<input value={target} maxLength={500}
           onChange={event=>setTarget(event.target.value)}/></label>}
         {page==='Rate Books'&&<div className="filters">
           <label>Record type<select value={kind} onChange={event=>setKind(event.target.value)}>{factKinds.map(type=><option key={type}>{type}</option>)}</select></label>
           <label>Jurisdiction<input value={jurisdiction} onChange={event=>setJurisdiction(event.target.value)}/></label>
           <label>Product<input value={product} onChange={event=>setProduct(event.target.value)}/></label>
           <label>Effective date<input type="date" value={date} onChange={event=>setDate(event.target.value)}/></label>
           <label>Edition<input value={edition} onChange={event=>setEdition(event.target.value)}/></label>
           <label>Group by<select value={group} onChange={event=>setGroup(event.target.value)}><option value="">None</option>
             {['jurisdiction','product','edition','effective','status'].map(type=><option key={type}>{type}</option>)}</select></label>
         </div>}
         {(page==='XML & PCF'||page==='Gosu & Java'||page==='Documents')&&<label>File type<select value={extension} onChange={event=>setExtension(event.target.value)}>
           <option value="">All types</option>{(page==='XML & PCF'?['.xml','.pcf','.eti','.etx','.tti','.ttx']:
             page==='Gosu & Java'?['.gs','.gsx','.gr','.grs','.java']:['.pdf','.docx','.pptx','.doc','.ppt','.md'])
             .map(ext=><option key={ext}>{ext}</option>)}</select></label>}
         <button className="primary" disabled={busy}>{busy?'Working…':page==='Assistant'?'Ask':page==='Rate Books'?'Browse':'Search'}
           {['XML & PCF','Gosu & Java','Documents','Assistant'].includes(page)&&<AiBadge/>}</button>
       </form>
       <div aria-live="polite">{results()}</div>
     </>}
   </main>
 </div>;
}

createRoot(document.getElementById('root')).render(<App/>);
