import {useEffect,useState} from 'react';
import AiBadge from './AiBadge';
import {RatingInvestigation,RoutineCode,useLoad} from './workspace';

const operations=['added','updated','removed'];
const format = value => JSON.stringify(value);

export function Sources({items,request}) {
  const [details,setDetails]=useState({});
  return <ul className="impact-sources">{items.filter(Boolean).map((item,index)=><li key={index}>
    <span>{item.project}/{item.path}{item.line?':'+item.line:''}</span>
    {item.file_id&&item.line&&<button type="button" onClick={async()=>{
      if(details[index]){setDetails(previous=>({...previous,[index]:null}));return;}
      setDetails(previous=>({...previous,[index]:'Loading source…'}));
      try {
        const result=await request('/sources/'+item.file_id+'/lines?line='+item.line);
        setDetails(previous=>({...previous,[index]:result.text}));
      } catch(error){setDetails(previous=>({...previous,[index]:error.message}));}
    }}>{details[index]?'Hide source':'View source'}</button>}
    {details[index]&&<pre>{details[index]}</pre>}
  </li>)}</ul>;
}

function EditionSelect({label,editions,value,onChange,exclude,busy}) {
  return <label>{label}<select value={value} onChange={event=>onChange(event.target.value)} disabled={busy} required>
    <option value="">Select edition</option>
    {editions.map(book=><option key={book.id} value={book.id} disabled={String(book.id)===exclude}>
      {[book.name,book.edition&&'Edition '+book.edition,book.jurisdiction,book.effective,book.status].filter(Boolean).join(' · ')}
    </option>)}
  </select></label>;
}

function ImpactRoutine({request,Evidence,book,item}) {
  const [open,setOpen]=useState(false);
  const [view,setView]=useState('logic'), [question,setQuestion]=useState(null);
  const [insights,indexError]=useLoad(request,open?'/rating/books/'+book.id+'/insights':null);
  const matches=insights?.routines.filter(routine=>routine.name===item.routine);
  const routine=matches?.length===1?matches[0]:null;
  const [detail,detailError]=useLoad(request,routine?'/rating/routines/'+routine.id+'?allow_gosu_failure=true':null);
  const error=indexError||detailError;
  return <details onToggle={event=>{if(event.currentTarget.open)setOpen(true);}}>
    <summary>{item.routine} &middot; {item.table} &middot; {item.side} edition {book.edition}</summary>
    <p>{item.kind}</p><Sources items={item.sources} request={request}/>
    {error&&<p role="alert">{error}</p>}
    {open&&!error&&!detail&&(!insights||routine)&&<p role="status">Loading indexed routine...</p>}
    {insights&&!routine&&<p className="muted">No unique indexed routine matches this reference in the selected edition.</p>}
    {detail&&<>
      {detail.gosu_error&&<p className="notice">{detail.gosu_error}</p>}
      <RoutineCode data={detail} view={view} setView={setView}
        onExplain={(line,text)=>setQuestion({line,text})}/>
      {question&&<RatingInvestigation key={question.line} request={request} Evidence={Evidence}
        initialQuestion={question.text} scope={{book_id:book.id,routine_id:routine.id,xml_line:question.line}}/>}
    </>}
  </details>;
}

export default function ChangeImpact({request,Evidence}) {
  const [goal,setGoal]=useState(''),[editions,setEditions]=useState([]);
  const [source,setSource]=useState(''),[proposed,setProposed]=useState('');
  const [target,setTarget]=useState(''),[filter,setFilter]=useState('');
  const [busy,setBusy]=useState(''),[error,setError]=useState(''),[notice,setNotice]=useState('');
  const [report,setReport]=useState(null),[catalog,setCatalog]=useState([]);
  useEffect(()=>{
    let active=true;
    request('/ratebook-sync').then(value=>{if(active){setEditions(value.items);setCatalog(value.items);}})
      .catch(error=>{if(active)setError(error.message);});
    return ()=>{active=false;};
  },[request]);
  async function run(discover) {
    if(busy||!goal.trim()||(!discover&&(!source||!proposed||source===proposed)))return;
    setBusy(discover?'Finding editions…':'Comparing the exports and tracing dependencies…');
    setError('');setNotice('');setReport(null);
    try {
      const answer=await request('/rating/change-impact',{goal:goal.trim(),table_filter:filter.trim(),
        ...(target&&{target}),...(!discover&&{source_id:Number(source),proposed_id:Number(proposed)})});
      if(answer.status==='select_editions'){
        setEditions(answer.editions);
        const single=answer.editions.length===1;
        setSource(single?String(answer.editions[0].id):'');setProposed('');
        setNotice(single
          ? 'Only one indexed edition matches this goal. To compare this ratebook, index another edition. You can also load the Personal Auto demo pair below.'
          : answer.editions.length ? answer.message : 'No matching editions. Adjust the request or show all editions.');
      }else setReport(answer);
    }catch(error){setError(error.message);}
    finally{setBusy('');}
  }
  const demo=['1','2'].map(edition=>catalog.find(book=>book.name==='pa_rtm_demo_rating'&&book.edition===edition));
  function loadDemo() {
    setGoal('Compare Personal Auto demo editions 1 and 2 for collision coverage.');
    setEditions(catalog);setSource(String(demo[0].id));setProposed(String(demo[1].id));
    setFilter('');setTarget('');setNotice('');setError('');setReport(null);
  }
  const totals=report&&Object.fromEntries(operations.map(operation=>[operation,
    report.changes.reduce((total,table)=>total+table.counts[operation],0)]));
  return <>
    <form className="panel form impact-form" onSubmit={event=>{event.preventDefault();run(false);}}>
      <div><h2>Analyze a Ratebook Change</h2><p className="muted">Compare exported rows, trace affected routines, and review what the proposed edition would send.</p></div>
      <label>Investigation goal<textarea rows={3} maxLength={3000} value={goal} onChange={event=>setGoal(event.target.value)}
        placeholder="Compare Michigan Personal Auto editions for collision coverage" required/></label>
      <div className="actions">
        <button type="button" disabled={!!busy||!goal.trim()} onClick={()=>run(true)}>Find matching editions</button>
        <button type="button" disabled={!!busy} onClick={async()=>{
          try{setEditions((await request('/ratebook-sync')).items);setNotice('');}
          catch(error){setError(error.message);}
        }}>Show all editions</button>
        {demo.every(Boolean)&&<button type="button" disabled={!!busy} onClick={loadDemo}>Load Personal Auto demo pair</button>}
      </div>
      <div className="impact-editions">
        <EditionSelect label="Source edition" editions={editions} value={source} onChange={setSource} exclude={proposed} busy={!!busy}/>
        <span aria-hidden="true">→</span>
        <EditionSelect label="Proposed edition" editions={editions} value={proposed} onChange={setProposed} exclude={source} busy={!!busy}/>
      </div>
      <div className="filters">
        <label>Table code filter (optional)<input value={filter} maxLength={120} onChange={event=>setFilter(event.target.value)}/></label>
        <label>Target system (optional)<select value={target} onChange={event=>setTarget(event.target.value)}>
          <option value="">Analyze without a target</option><option value="destination">Rate Book Destination</option>
        </select></label>
      </div>
      <button className="primary ai-action" disabled={!!busy||!goal.trim()||!source||!proposed||source===proposed}>Run impact analysis <AiBadge/></button>
    </form>
    {(busy||notice)&&<p role="status" className="notice">{busy||notice}</p>}
    {error&&<p role="alert" className="notice">{error}</p>}
    {report&&<div className="impact-report">
      <section className="panel"><h2>Change impact report</h2><p className="prose">{report.scope.goal}</p>
        <dl className="scope">
          <div><dt>Source edition</dt><dd>{report.scope.source.name} · {report.scope.source.edition}</dd></div>
          <div><dt>Proposed edition</dt><dd>{report.scope.proposed.name} · {report.scope.proposed.edition}</dd></div>
          <div><dt>Scope</dt><dd>{report.scope.table_filter||'All tables'} · {report.scope.tables_compared} codes checked</dd></div>
        </dl>
        <Sources items={[report.scope.source.source,report.scope.proposed.source]} request={request}/>
      </section>
      <section className="panel"><h2>Rate row changes</h2>
        <p className="muted">Counts cover directly exported rows. Based-on tables appear as references.</p>
        <div className="metrics">{operations.map(operation=><div key={operation}><strong>{totals[operation].toLocaleString()}</strong><span>{operation}</span></div>)}</div>
        {!report.changes.length&&<p>{report.scope.tables_compared?'No differences in the compared tables.':'No table codes matched this scope.'}</p>}
        {report.changes.map(table=><details key={table.table}><summary><strong>{table.table}</strong> · {table.table_change} · {operations.map(operation=>table.counts[operation]+' '+operation).join(' · ')}</summary>
          <Sources items={[table.source,table.proposed]} request={request}/>
          {table.schema_changed&&<p>Exported column definitions changed.</p>}
          {(table.based_on.source||table.based_on.proposed)&&<p>Based-on references: {table.based_on.source||'—'} → {table.based_on.proposed||'—'}</p>}
          {table.warning&&<p className="notice">{table.warning}</p>}
          {table.truncated&&<p>Showing the first {report.row_sample_limit} rows per change type. Totals include all matched rows.</p>}
          <div className="data-scroll"><table><thead><tr><th>Change</th><th>Source values and line</th><th>Proposed values and line</th></tr></thead>
            <tbody>{operations.flatMap(operation=>table.rows[operation].map((row,index)=>{
              const before=operation==='updated'?row.before:operation==='removed'?row:null;
              const after=operation==='updated'?row.after:operation==='added'?row:null;
              return <tr key={operation+index}><td>{operation}</td><td>{before?format(before.values)+' · line '+before.line:'—'}</td>
                <td>{after?format(after.values)+' · line '+after.line:'—'}</td></tr>;
            }))}</tbody></table></div>
        </details>)}
      </section>
      <section className="panel"><h2>Affected routines</h2>
        {!report.affected_routines.length&&<p>No links to changed tables were established in the available evidence.</p>}
        {report.affected_routines.map((item,index)=><ImpactRoutine key={index} item={item}
          book={report.scope[item.side]} request={request} Evidence={Evidence}/>)}
      </section>
      <section className="panel"><h2>Unresolved dependencies</h2>
        {!report.unresolved.length&&<p>No unresolved dependencies were found in the inspected scope.</p>}
        {report.unresolved.map((item,index)=><details key={index}><summary>{item.routine&&item.routine+' · '}{item.subject}</summary>
          <p>{item.reason}</p><Sources items={item.sources} request={request}/></details>)}
      </section>
      {report.target&&<section className="panel"><h2>Proposed target updates</h2>
        <p><strong>{report.target.target}</strong> · {report.target.status.replaceAll('_',' ')} · Read-only preview</p>
        <p>{report.target.artifact.kind} · {report.target.artifact.book} · Edition {report.target.artifact.edition}</p>
        <details><summary>Export details</summary><p>{report.target.artifact.size_bytes.toLocaleString()} bytes · SHA-256 <code>{report.target.artifact.sha256}</code></p>
          <Sources items={[report.target.artifact.source]} request={request}/></details>
        {report.target.gaps.length>0&&<ul>{report.target.gaps.map((gap,index)=><li key={index}>{gap.table&&gap.table+' · '}{gap.reason}</li>)}</ul>}
        {report.target.mapped_rows.map(item=><details key={item.source_table}><summary>{item.source_table} → {item.table}</summary>
          <pre>{JSON.stringify(item.operations,null,2)}</pre></details>)}
      </section>}
      <section className="panel"><h2>Document context</h2>
        {report.documents.status==='embeddings_pending'?<p>Document context was unavailable while embeddings are pending.</p>:
          report.documents.sources.length?<Evidence sources={report.documents.sources}/>:<p>No matching document excerpts were found.</p>}
      </section>
      <section className="panel"><h2>Analysis steps</h2><ol>{report.steps.map(step=><li key={step.tool}>
        <strong>{step.tool.replaceAll('_',' ')}</strong> · {step.decision}. {step.result}
      </li>)}</ol></section>
    </div>}
  </>;
}
