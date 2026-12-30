import {useEffect,useRef,useState} from 'react';
import RateBookSync from './RateBookSync';
import AiBadge from './AiBadge';
import {ChatText,streamReply} from './ChatMessage';

const number = n => (n ?? 0).toLocaleString();
const chartColors = ['#087de2','#04a773','#854ce0','#ef943b'];

function dateTime(value) {
  return value ? new Date(value.replace(' ','T')+'Z').toLocaleString() : '—';
}

function TableInsights({data,openBook}) {
  const total=data.counts.table||0;
  const top=data.jurisdictions.slice(0,3);
  const other=total-top.reduce((sum,item)=>sum+item.count,0);
  const groups=other>0?[...top,{value:'Other',count:other}]:top;
  let end=0;
  const stops=groups.map((item,index)=>{
    const start=end;
    end+=total?item.count/total*100:0;
    return chartColors[index]+' '+start+'% '+end+'%';
  });
  const ranked=data.books.filter(book=>Number.isInteger(book.table_count))
    .sort((a,b)=>b.table_count-a.table_count||a.name.localeCompare(b.name)).slice(0,5);
  return <section className="panel jurisdiction-panel"><h2>Rate Table Insights</h2>
    <div className="portfolio-chart">
      <div className="portfolio-donut" style={{background:stops.length?'conic-gradient('+stops.join(',')+')':'#e5ecf4'}}>
        <div><strong>{number(total)}</strong><span>Rate Tables</span></div>
      </div>
      <ul className="chart-legend" aria-label="Rate Tables by jurisdiction">{groups.map((item,index)=>
        <li key={item.value}><i style={{background:chartColors[index]}}/><span>{item.value||'Unspecified'}</span>
          <strong>{Math.round(item.count/total*100)}%</strong></li>)}</ul>
      {!!ranked.length&&<div className="top-books"><h3>Top Rate Books</h3>
        {ranked.map(item=><div key={item.id}><button className="library-link" onClick={()=>openBook(String(item.id))}>{item.attrs.BookName||item.name}</button>
          <strong>{number(item.table_count)} tables</strong></div>)}</div>}
    </div>
  </section>;
}

export function useLoad(request,path,revision) {
  const [value,setValue]=useState(null), [error,setError]=useState('');
  useEffect(()=>{
    let active=true;
    setValue(null);setError('');
    if(path)request(path).then(result=>{if(active)setValue(result);}).catch(reason=>{if(active)setError(reason.message);});
    return ()=>{active=false;};
  },[request,path,revision]);
  return [value,error];
}

export function useTables(request,book,filter='',selected='') {
  return useLoad(request,book?'/rating/books/'+book+'/tables?'+new URLSearchParams({q:filter,selected:selected||0}):null);
}

export function BookSelect({books,value,onChange,label='Rate Book'}) {
  return <label>{label}<select value={value} onChange={e=>onChange(e.target.value)}>
    <option value="">Select a Rate Book</option>{books.map(book=><option key={book.id} value={book.id}>
      {book.attrs.BookName||book.name} · {book.jurisdiction||'Unspecified jurisdiction'} · Ed. {book.edition||'—'}
    </option>)}</select></label>;
}

export function Table({headers,rows}) {
  return <div className="data-scroll"><table><thead><tr>{headers.map(header=><th key={header} scope="col">{header}</th>)}</tr></thead>
    <tbody>{rows.map((row,i)=><tr key={i}>{row.map((value,j)=><td key={j}>{value ?? '—'}</td>)}</tr>)}</tbody></table></div>;
}

export function TableOrigin({detail}) {
  if(!detail.based_on)return null;
  const base=detail.based_on_table;
  const edition=[base?.book_name||base?.book_code,base?.jurisdiction,base?.edition&&'Edition '+base.edition]
    .filter(Boolean).join(' · ');
  return <>
    {base?<p className="muted">Inherits from {base.name}{edition&&' ('+edition+')'}.</p>:
      <p className="notice">The referenced base table could not be resolved in the indexed exports.</p>}
    <details><summary>Technical details</summary><p>BasedOnTable PublicID <code>{detail.based_on}</code></p></details>
  </>;
}

function routineValue(fields) {
  if(fields.TableCode)return 'table['+JSON.stringify(fields.TableCode)+']';
  if(fields.FunctionName)return 'function['+JSON.stringify(fields.FunctionName)+']';
  if(fields.ConstantValue)return fields.ConstantValue;
  if(fields.CovTermCode)return 'coverage['+JSON.stringify(fields.CovTermCode)+']';
  return [fields.InScopeParam,fields.InScopeValue].filter(Boolean).join('.')||
    [fields.VariableName,fields.VariableFieldName].filter(Boolean).join('.')||fields.OperandType||'';
}

export function RoutineCode({data,view,setView,onExplain}) {
  const [copyStatus,setCopyStatus]=useState('');
  useEffect(()=>setCopyStatus(''),[data.routine.id,view]);
  function heading(step) {
    const fields=step.fields;
    const target=fields.StoreLocation||[fields.InScopeParam,fields.InScopeValue].filter(Boolean).join('.');
    return ['step',fields.SortOrder,fields.StepType,target].filter(Boolean).join(' ');
  }
  function args(operand) {
    return operand.arguments.map((arg,i)=>(arg.Parameter||String(i+1))+' = '+routineValue(arg)).join(', ');
  }
  const xmlLines=data.xml.split(/\r?\n/);
  const gosuText=data.gosu.flatMap(item=>item.matches.flatMap(match=>[
    '// '+match.path+':'+match.line,...match.excerpts.map(excerpt=>excerpt.body)
  ])).join('\n\n');
  const text=view==='gosu'?gosuText:view==='xml'?data.xml:data.steps.map(step=>[heading(step),...step.operands.map(operand=>
    '  '+[operand.fields.OperatorType,routineValue(operand.fields),args(operand)&&'('+args(operand)+')'].filter(Boolean).join(' '))
  ].join('\n')).join('\n');
  async function copy() {
    try {await navigator.clipboard.writeText(text);setCopyStatus('Copied');}
    catch {setCopyStatus('Copy unavailable');}
  }
  const operators={addition:'+',subtraction:'−',multiplication:'×',division:'÷'};
  return <div className="routine-view">
    <div className="routine-toolbar"><div className="routine-switch" aria-label="Code view">
      <button aria-pressed={view==='logic'} onClick={()=>setView('logic')}>Calculation logic</button>
      <button aria-pressed={view==='xml'} onClick={()=>setView('xml')}>Routine XML</button>
      <button aria-pressed={view==='gosu'} onClick={()=>setView('gosu')}>Gosu source</button>
    </div><button className="copy-code" onClick={copy} disabled={!text}>{copyStatus||'Copy code'}</button></div>
    {view==='gosu'?<section className="gosu-sources" aria-label="Gosu source declarations">
      {data.gosu.length?data.gosu.map(item=><article key={item.signature}>
        <h3><code>{item.signature}</code></h3><p className="muted">Referenced at XML {item.xml_lines.length===1?'line':'lines'} {item.xml_lines.join(', ')}</p>
        <button type="button" onClick={()=>onExplain(item.xml_lines[0], 'Explain this function and what the XML passes to it.')}>Explain function <AiBadge/></button>
        {item.matches.length?item.matches.map(match=><section key={match.path+':'+match.line}>
          <p className="source"><strong>{match.symbol}</strong> · {match.project}/{match.path}:{match.line}</p>
          <div className="routine-editor" tabIndex={0} aria-label={match.symbol+' Gosu source'}>
            {match.excerpts.flatMap(excerpt=>{
              const start=Number(/lines (\d+)/.exec(excerpt.location)?.[1]);
              return excerpt.body.split('\n').map((line,i)=><div className="code-line" key={start+i}>
                <span className="code-gutter">{start+i}</span><code>{line.split(/("(?:\\.|[^"\\])*"|\b(?:function|return|if|else|var|new|throw|true|false|null)\b)/g)
                  .map((token,j)=>j%2?<span key={j} className={token.startsWith('"')?'code-value':'code-tag'}>{token}</span>:token)}</code></div>);
            })}
          </div>
        </section>):<p className="muted">No matching declaration in the indexed Gosu files.</p>}
      </article>):<p className="muted">This routine exports no named function operands.</p>}
      <p className="muted">Lookup index {data.gosu_backend==='postgresql'?'PostgreSQL':'SQLite'} · Matches use the exported function name and parameter types.
        Runtime binding can depend on the rating configuration.</p>
    </section>:<><div className="routine-editor" tabIndex={0} aria-label={view==='xml'?'Routine XML':'Calculation logic'}>
      {view==='xml'?xmlLines.map((line,i)=><div className="code-line" key={i}>
        <span className="code-gutter">{i+1}</span><code>{line.split(/(<[^>]*>)/g).map((part,j)=>
          j%2?<span className="code-tag" key={j}>{part.split(/("[^"]*")/g).map((token,k)=>
            k%2?<span className="code-argument" key={k}>{token}</span>:token)}</span>:part)}</code>
      </div>):data.steps.map((step,i)=><div className="code-step" key={i}>
        <div className="code-line code-step-title"><span className="code-gutter" title="Source XML line">{step.line}</span>
          <div className="code-step-heading">
            <code><span className="code-tag">step {step.fields.SortOrder||i+1}</span>{'  '}<span className="code-op">{step.fields.StepType}</span>{'  '}
              {step.fields.StoreLocation||[step.fields.InScopeParam,step.fields.InScopeValue].filter(Boolean).join('.')}</code>
            <button type="button" onClick={()=>onExplain(step.line, 'Explain this calculation step, its inputs, and where the result goes.')}>Explain this step <AiBadge/></button>
          </div>
        </div>
        {step.operands.map((operand,j)=><div className="code-line" key={j}><span className="code-gutter" title="Source XML line">{operand.line}</span>
          <code>{'  '}<span className="code-op">{operators[operand.fields.OperatorType]||operand.fields.OperatorType}</span>{' '}
            <span className="code-value">{routineValue(operand.fields)}</span>
            {args(operand)&&<span className="code-argument">{' ('+args(operand)+')'}</span>}</code></div>)}
        {step.fields.Notes&&<div className="code-line"><span className="code-gutter"/><code className="code-note">{'  // '+step.fields.Notes}</code></div>}
      </div>)}
    </div>
    <p className="muted code-caption">{view==='xml'?'Line numbers are relative to this XML fragment.':'Ordered steps and operands from the export. Gutter numbers refer to the source XML.'}</p></>}
  </div>;
}

export function RatingInvestigation({request,scope,initialQuestion,Evidence,path='/chat',title}) {
  const [question,setQuestion]=useState(initialQuestion),[result,setResult]=useState(null);
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const panel=useRef(null);
  useEffect(()=>{
    if(scope.routine_id)panel.current?.scrollIntoView({block:'nearest'});
  },[scope.routine_id,scope.xml_line]);
  async function ask(event) {
    event.preventDefault();
    if(busy||!question.trim())return;
    setBusy(true);setError('');setResult(null);
    try {setResult(await request(path,{question:question.trim(),...scope}));}
    catch(reason){setError(reason.message);}
    finally {setBusy(false);}
  }
  return <section className="panel" ref={panel}>
    <h3>{title||'Ask about '+(scope.xml_line?'XML line '+scope.xml_line:scope.routine_id?'this routine':'this table')} <AiBadge/></h3>
    <form className="form" onSubmit={ask} aria-busy={busy}>
      <label>Question<textarea value={question} onChange={event=>setQuestion(event.target.value)} maxLength={4000} required/></label>
      <button type="submit" className="primary ai-action" disabled={busy||!question.trim()}>
        {busy?'Investigating…':'Ask'} <AiBadge/>
      </button>
    </form>
    {error&&<p className="notice" role="alert">{error}</p>}
    {result&&<article aria-live="polite">
      <ChatText text={result.answer}/>{result.explanation&&<ChatText text={result.explanation}/>}
      {!!result.findings?.length&&<ul className="routine-findings">
        {result.findings.map(item=><li key={item.reference}>
          <strong>{item.title}</strong>
          <p>{item.description}</p>
          <small className="muted">[{item.reference}]{item.line&&' XML line '+item.line}</small>
        </li>)}
      </ul>}
      {result.limitations&&<p className="muted">{result.limitations}</p>}
      {result.notices?.map(notice=><p className="notice" key={notice}>{notice}</p>)}
      {!!result.tools?.length&&<p className="muted">MCP tools used · {result.tools.join(', ')}</p>}
      <Evidence sources={result.sources||[]}/>
    </article>}
  </section>;
}

export function Dashboard({request,compare,ingestion,onIngestion,Evidence,Facts,Graph,routineFocus=false}) {
  const [data,error]=useLoad(request,'/rating/dashboard');
  const [book,setBook]=useState(''),[name,setName]=useState(''),[selected,setSelected]=useState(''),[offset,setOffset]=useState(0);
  const [routineId,setRoutineId]=useState('');
  const [codeView,setCodeView]=useState('logic');
  const [investigation,setInvestigation]=useState(null);
  const [librarySearch,setLibrarySearch]=useState('');
  const [jurisdiction,setJurisdiction]=useState(''),[policyLine,setPolicyLine]=useState(''),[libraryPage,setLibraryPage]=useState(0);
  const [effective,setEffective]=useState('');
  const [tables,tablesError]=useTables(request,book,name,selected);
  const [detail,detailError]=useLoad(request,selected?'/rating/tables/'+selected+'?offset='+offset:null);
  const [insights,insightsError]=useLoad(request,book?'/rating/books/'+book+'/insights':null);
  const current=data?.books.find(item=>String(item.id)===book);
  const routine=insights?.routines.find(item=>String(item.id)===routineId) || insights?.routines[0];
  const [routineDetail,routineError]=useLoad(request,routine?'/rating/routines/'+routine.id:null);
  function changeBook(value){setBook(value);setRoutineId('');setSelected('');setName('');setOffset(0);setCodeView('logic');}
  function inspect(id){setSelected(String(id));setOffset(0);}
  if(error)return <p className="notice" role="alert">{error}</p>;
  if(!data)return <p role="status">Loading rating inventory…</p>;
  const results=data.books.filter(item=>
    (!jurisdiction||item.jurisdiction===jurisdiction)&&(!policyLine||item.product===policyLine)&&(!effective||item.effective===effective)&&
    [item.name,item.attrs.BookName,item.jurisdiction,item.product,item.path,item.public_id].filter(Boolean).join(' ')
      .toLowerCase().includes(librarySearch.trim().toLowerCase()));
  const embedded=ingestion?.embedded_chunks||0, totalChunks=ingestion?.embedding_target_chunks??ingestion?.chunks??0;
  const percent=totalChunks?Math.floor(100*embedded/totalChunks):0;
  const jobs=data.recent_jobs?.length?data.recent_jobs:ingestion?.job?[ingestion.job]:[];
  const lastIndex=jobs.find(job=>job.state.startsWith('completed'));
  const hasBookCounts=data.books.some(item=>Number.isInteger(item.table_count));
  const flow=[['Rate Book','▤',data.counts.book],['Rate Table','▦',data.counts.table],['Rate Routine','⌘',data.counts.routine]];
  if(data.gosu_files!==undefined)flow.push(['Gosu files','‹/›',data.gosu_files]);
  return <>
    <section className="rating-hero">
      <div><h1>{routineFocus?'Routine Analysis':'Ratebook Explorer'}</h1>
        <p>{routineFocus?'Inspect exported steps and Gosu references.':'Browse exported ratebooks, factors, and calculation routines.'}</p></div>
      {book?<BookSelect books={data.books} value={book} onChange={changeBook}/>:
        <div className="portfolio-status"><span className="online-badge">● Online</span><span>Last completed index · {dateTime(lastIndex?.updated)}</span></div>}
    </section>
    <div className="metrics rating-metrics" aria-label="XML inventory totals">{[['book','Rate Books','▤'],['table','Rate Tables','▦'],['routine','Rate Routines','⌘'],['factor','Rate Factors','☷']].map(([key,label,icon])=>
      <div key={key} className={'metric-'+key}><span className="metric-icon" aria-hidden="true">{icon}</span><div className="metric-text">
        <strong>{number(data.counts[key])}</strong><span>{label}</span></div></div>)}</div>
    {!book&&<div className="portfolio-overview">
    <section className="panel portfolio-library">
        <h2>Select a Rate Book</h2>
      <label>Search books<input type="search" value={librarySearch} placeholder="Name, code, policy line, or XML file"
        onChange={e=>{setLibrarySearch(e.target.value);setLibraryPage(0);}}/></label>
      <div className="library-filters">
        <label>Policy line<select value={policyLine} onChange={e=>{setPolicyLine(e.target.value);setLibraryPage(0);}}>
          <option value="">All policy lines</option>{[...new Set(data.books.map(item=>item.product).filter(Boolean))].sort().map(value=><option key={value}>{value}</option>)}</select></label>
        <label>Jurisdiction<select value={jurisdiction} onChange={e=>{setJurisdiction(e.target.value);setLibraryPage(0);}}>
          <option value="">All jurisdictions</option>{[...new Set(data.books.map(item=>item.jurisdiction).filter(Boolean))].sort().map(value=><option key={value}>{value}</option>)}</select></label>
        <label>Effective date<select value={effective} onChange={e=>{setEffective(e.target.value);setLibraryPage(0);}}>
          <option value="">All effective dates</option>{[...new Set(data.books.map(item=>item.effective).filter(Boolean))].sort().reverse().map(value=><option key={value}>{value}</option>)}</select></label>
      </div>
      <Table headers={['Rate Book','Policy line','Jurisdiction','Effective date',...(hasBookCounts?['Tables']:[]),'Status']}
        rows={results.slice(libraryPage*4,libraryPage*4+4).map(item=>[
            <button className="library-link" onClick={()=>changeBook(String(item.id))}>{item.attrs.BookName||item.name}</button>,
            item.product||'—',item.jurisdiction||'—',item.effective||'—',...(hasBookCounts?[number(item.table_count)]:[]),
            <span className={'book-status '+(item.status||'').toLowerCase()}>{item.status||'Unspecified'}</span>
          ])}/>
      <div className="section-heading library-footer"><span className="muted">{results.length?
        'Showing '+(libraryPage*4+1)+'–'+Math.min((libraryPage+1)*4,results.length)+' of '+number(results.length):'No matching books'}</span>
        <div className="actions"><button disabled={!libraryPage} onClick={()=>setLibraryPage(libraryPage-1)}>Previous</button>
          <button disabled={(libraryPage+1)*4>=results.length} onClick={()=>setLibraryPage(libraryPage+1)}>Next</button></div></div>
    </section>
    <div className="portfolio-side">
      <section className="panel"><h2>Dependency Map</h2>
        <div className="portfolio-flow" style={{'--flow-count':flow.length}}>{flow.map(([label,icon,count])=>
          <div key={label}><strong aria-hidden="true">{icon}</strong><span>{label}</span><span>{number(count)}</span></div>)}</div>
        <p className="muted">Select a book to trace its exported routine references.</p>
      </section>
      <section className="panel"><div className="section-heading"><h2>Ingestion Health</h2><button className="library-link" onClick={onIngestion}>Open monitor</button></div>
        {ingestion?<><dl className="health-list">
          <div><dt>{data.xml_files===undefined?'Parsed files':'XML files indexed'}</dt><dd>{number(data.xml_files??ingestion.files?.parsed)}</dd></div>
          <div><dt>Failed files</dt><dd>{number(ingestion.files?.failed)}</dd></div>
          <div><dt>Current stage</dt><dd>{ingestion.job?.stage||'No active job'}</dd></div>
        </dl><label>Embeddings · {percent}%<progress max={totalChunks||1} value={embedded}/></label></>:
          <p className="muted">Ingestion status unavailable.</p>}
      </section>
    </div>
    <TableInsights data={data} openBook={changeBook}/>
    <section className="panel activity-panel"><div className="section-heading"><h2>Recent Ingestion Activity</h2>
      <button className="library-link" onClick={onIngestion}>Open monitor</button></div>
      {jobs.length?<ul>{jobs.map(job=><li key={job.id} data-state={job.state}><time>{dateTime(job.updated)}</time>
        <strong>{job.state.replaceAll('_',' ')} · {job.stage}</strong><span>{job.message||number(job.processed)+' files processed'}</span>
      </li>)}</ul>:<p className="muted">No ingestion jobs recorded.</p>}
    </section></div>}
    {current&&<section className="panel book-overview">
      <div className="section-heading"><div><h2>{current.attrs.BookName||current.name}</h2>
        <p className="muted">{current.jurisdiction||'Unspecified jurisdiction'} · Edition {current.edition||'—'} · Effective {current.effective||'unspecified'}</p></div>
        <span className="chip">{current.status||'Status unspecified'}</span></div>
      {insights&&<div className="metrics"><div><strong>{number(insights.tables.length)}</strong><span>Rate Tables</span></div>
        <div><strong>{number(insights.row_count)}</strong><span>Directly exported rows</span></div>
        <div><strong>{number(insights.routines.length)}</strong><span>Routine definitions</span></div></div>}
      {insights&&<dl className="book-metadata">
        {[['Policy line','PolicyLine'],['Offering','BookOffering'],['Expiration date','ExpirationDate'],['Cascaded lookup','CascadedLookup']].map(([label,key])=>
          <div key={key}><dt>{label}</dt><dd>{insights.metadata[key]||'Unspecified'}</dd></div>)}
      </dl>}
      <p className="source">{current.project}/{current.path}</p>
      <RateBookSync key={current.id} bookId={current.id} request={request}/>
    </section>}
    {current&&<section className="panel book-chat">
      <h2>Ask this Rate Book <AiBadge/></h2>
      <p className="muted">Ask about {current.attrs.BookName||current.name}, edition {current.edition||'unspecified'}.</p>
      <Conversation key={current.id} bookId={current.id}
        scopeKey={current.project+'/'+current.path+'#'+current.location} Evidence={Evidence} Facts={Facts} Graph={Graph}/>
    </section>}
    {insightsError&&<p className="notice" role="alert">{insightsError}</p>}
    {book&&!insights&&!insightsError&&<p role="status">Loading Rate Book insights…</p>}
    {insights&&<section className="panel review-panel">
      <h2>Export coverage</h2>
      <div className="review-metrics">{[['based_on','Based-on links'],['no_direct_rows','Tables without direct rows'],
        ['missing_definition','Missing definitions'],['unresolved_references','Unresolved routine links']].map(([key,label])=>
        <div key={key} data-attention={['missing_definition','unresolved_references'].includes(key)&&insights.review[key]>0}>
          <strong>{number(insights.review[key])}</strong><span>{label}</span></div>)}</div>
      <details><summary>Review tables without rows, with based-on links, or missing definitions</summary>
        <Table headers={['Rate Table','Direct rows','Based on','Definition','XML line']} rows={insights.tables
          .filter(item=>item.based_on||!item.rows||item.definition_found===false).map(item=>[
            <button className="library-link" onClick={()=>inspect(item.id)}>{item.name}</button>,
            number(item.rows),item.based_on||'—',item.definition_found?'In export':'Missing',item.line
          ])}/></details>
    </section>}
    {insights&&<div className="insight-grid">
      <section className="panel"><h2>Calculation dependency map</h2>
        {routine?<><label>Calculation routine<select value={routine.id} onChange={event=>setRoutineId(event.target.value)}>
          {insights.routines.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
          <div className="calc-map"><div><h3>Referenced tables</h3>
            {routine.tables.length?routine.tables.map(item=>item.id?
              <button key={item.name} onClick={()=>inspect(item.id)}>{item.name}</button>:
              <p key={item.name}>{item.name} <small className="muted">Unresolved in this export</small></p>):
              <p className="muted">No table references in this routine.</p>}</div>
            <div className="calc-routine"><h3>{routine.name}</h3><p>XML line {routine.line}</p>
              <a href="#routine-code">View routine code</a></div></div>
        </>:<p className="muted">No routine definitions in this export.</p>}
      </section>
      <section className="panel"><h2>Largest tables by exported rows</h2>
        {insights.tables.length?insights.tables.slice(0,8).map(item=><div className="distribution-row" key={item.id}>
          <button onClick={()=>inspect(item.id)}>{item.name}</button>
          <meter min={0} max={Math.max(1,insights.tables[0].rows)} value={item.rows} aria-label={item.name+' rows'}/>
          <strong>{number(item.rows)}</strong></div>):<p className="muted">No tables in this export.</p>}
        <p className="muted">Counts use rows directly attached to each table in the XML export.</p>
      </section>
    </div>}
    {routine&&<section className="panel routine-steps" id="routine-code"><h2>{routine.name} · Routine code</h2>
      {routineError?<p className="notice" role="alert">{routineError}</p>:!routineDetail?<p role="status">Loading routine operands…</p>:<>
        <p className="source">{routineDetail.routine.path} · Parameter set {routineDetail.parameter_set||'unspecified'}</p>
        <RoutineCode data={routineDetail} view={codeView} setView={setCodeView}
          onExplain={(line,question)=>setInvestigation({book,routine:routine.id,line,question})}/>
        <button type="button" onClick={()=>setInvestigation({book,routine:routine.id,question:'Explain how this routine calculates its result.'})}>Explain routine <AiBadge/></button>
        {investigation?.book===book&&investigation.routine===routine.id&&
          <RatingInvestigation key={book+':'+routine.id+':'+(investigation.line||0)}
            request={request} Evidence={Evidence} initialQuestion={investigation.question}
            scope={{book_id:Number(book),routine_id:routine.id,xml_line:investigation.line}}/>}
        <details><summary>Step fields and argument mappings</summary>
        {routineDetail.steps.length?routineDetail.steps.map(step=>
          <details key={step.line}><summary><strong>{step.fields.StepType||'Step'}</strong>
            {step.fields.SortOrder&&' · Order '+step.fields.SortOrder} · XML line {step.line}</summary>
            {!!step.fields.Notes&&<p>{step.fields.Notes}</p>}
            <Table headers={['Operand','Operator','Table / function / value','XML line']} rows={step.operands.map(operand=>[
              operand.fields.OperandType,operand.fields.OperatorType,
              operand.fields.TableCode||operand.fields.FunctionName||operand.fields.ConstantValue||
                [operand.fields.InScopeParam,operand.fields.InScopeValue].filter(Boolean).join('.')||operand.fields.VariableName,
              operand.line
            ])}/>
            <details><summary>Fields and argument mappings</summary><pre>{JSON.stringify({step:step.fields,operands:step.operands},null,2)}</pre></details>
          </details>):<p className="muted">No calculation steps were exported for this routine.</p>}
        </details>
      </>}</section>}
    <section className="panel form">
      <h2>Inspect a Rate Table</h2>
      {!book&&<p className="muted">Select a Rate Book above to inspect its tables.</p>}
      {book&&<><label>Filter table codes<input value={name} onChange={e=>setName(e.target.value)}/></label>
        <label>Rate Table<select value={selected} onChange={e=>{setSelected(e.target.value);setOffset(0);}}>
          <option value="">Select a Rate Table</option>{tables?.items.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>{tables?.more&&<small className="muted">Showing 25 matches. Use the code filter to narrow the list.</small>}</>}
      {tablesError&&<p role="alert">{tablesError}</p>}
    </section>
    {detailError&&<p className="notice" role="alert">{detailError}</p>}
    {selected&&!detail&&!detailError&&<p role="status">Loading exported rows…</p>}
    {detail&&<section className="panel">
      <div className="section-heading"><div><h2>{detail.table.name}</h2><p className="muted">{detail.book?.name} · Edition {detail.table.edition} · {detail.table.effective||'Unspecified effective date'}</p></div>
        <button className="primary" onClick={()=>compare({book,table:selected,code:detail.table.name})}>Compare this table</button></div>
      <div className="metrics"><div><strong>{number(detail.row_count)}</strong><span>Exported rows</span></div>
        <div><strong>{number(detail.columns.filter(item=>item.role==='Parameter').length)}</strong><span>Match parameters</span></div>
        <div><strong>{number(detail.statistics.length)}</strong><span>Numeric factors</span></div></div>
      <TableOrigin detail={detail}/>
      {!detail.definition_found&&<p className="notice">The export does not contain the referenced table definition.</p>}
      {detail.definition_line&&<p className="source">Table definition · XML line {detail.definition_line}</p>}
      <h3>Columns and match operations</h3>
      <details><summary>Ask about this table <AiBadge/></summary>
        <RatingInvestigation key={book+':'+selected} request={request} Evidence={Evidence}
          initialQuestion="Explain how this table matches inputs and which factors it returns."
          scope={{book_id:Number(book),table_id:detail.table.id}}/>
      </details>
      <Table headers={['Column','Role','Type','Scale','Match operation','XML line']} rows={detail.columns.map(item=>[item.name,item.role,item.type,item.scale,item.match,item.line])}/>
      {!!detail.statistics.length&&<><h3>Factor ranges</h3><Table headers={['Factor','Numeric values','Minimum','Maximum']} rows={detail.statistics.map(item=>[item.name,item.numeric,item.min,item.max])}/></>}
      <h3>Exported rows</h3>
      {detail.row_count?<>
        <Table headers={['XML line',...detail.columns.map(item=>item.name)]} rows={detail.rows.map(row=>[row.line,...detail.columns.map(item=>row.values[item.physical])])}/>
        <div className="actions"><button disabled={!offset} onClick={()=>setOffset(offset-25)}>Previous</button>
          <button disabled={offset+25>=detail.row_count} onClick={()=>setOffset(offset+25)}>Next</button></div>
      </>:<p className="muted">No direct rows in this export.</p>}
      {!!detail.references.length&&<><h3>Routine references in this export</h3>
        <Table headers={['Routine or step','XML location','Line']} rows={detail.references.map(ref=>[ref.name,ref.location,ref.line])}/></>}
      <p className="source">{detail.table.project}/{detail.table.path} · {detail.table.location} · line {detail.table.line}</p>
    </section>}
  </>;
}

function CompareSide({label,books,book,setBook,table,setTable,mode,request}) {
  const [filter,setFilter]=useState('');
  const [tables,error]=useTables(request,mode==='tables'?book:'',filter,table?.id);
  const options=tables?.items||[];
  return <section className="compare-side"><h2>{label}</h2>
    <BookSelect books={books} value={book} onChange={value=>{setBook(value);setFilter('');}}/>
    {mode==='tables'&&book&&<><label>Filter table codes<input maxLength={250} value={filter} onChange={e=>setFilter(e.target.value)}/></label>
      <label>Rate Table<select value={table?.id||''} onChange={e=>setTable(options.find(item=>String(item.id)===e.target.value))}>
        <option value="">Select a Rate Table</option>
        {table?.id&&!options.some(item=>String(item.id)===String(table.id))&&<option value={table.id}>{table.name}</option>}
        {options.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label></>}
    {error&&<p role="alert">{error}</p>}
  </section>;
}

export function Compare({request,initial,Evidence}) {
  const [catalog,error]=useLoad(request,'/rating/dashboard');
  const [mode,setMode]=useState(initial?'tables':'books');
  const [left,setLeft]=useState(initial?.book||''),[right,setRight]=useState('');
  const [baselineTable,setBaselineTable]=useState(initial?{id:initial.table,name:initial.code}:null);
  const [manualTable,setManualTable]=useState(null);
  const [result,setResult]=useState(null),[problem,setProblem]=useState(''),[busy,setBusy]=useState(false);
  const baselineCode=baselineTable?.name;
  const matchPath=mode==='tables'&&right&&baselineCode&&manualTable===null
    ?'/rating/books/'+right+'/tables?'+new URLSearchParams({q:baselineCode,exact:'true'}):null;
  const [matches,matchError]=useLoad(request,matchPath);
  const currentMatch=matchPath&&matches?.book_id===Number(right)&&matches.code===baselineCode?matches:null;
  const autoTable=currentMatch?.items.length===1?currentMatch.items[0]:null;
  const comparisonTable=manualTable??autoTable;
  const first=mode==='tables'?baselineTable?.id:left, second=mode==='tables'?comparisonTable?.id:right;
  const differentCodes=mode==='tables'&&baselineCode&&comparisonTable?.name&&
    baselineCode.toLowerCase()!==comparisonTable.name.toLowerCase();
  async function submit(event){
    event.preventDefault();setBusy(true);setProblem('');setResult(null);
    try {setResult(await request(mode==='tables'?'/rating/compare-tables':'/ratebooks/compare',{left:Number(first),right:Number(second)}));}
    catch(err){setProblem(err.message);}finally{setBusy(false);}
  }
  if(error)return <p className="notice" role="alert">{error}</p>;
  if(!catalog)return <p role="status">Loading Rate Books…</p>;
  return <>
    <form className="panel form" onSubmit={submit}><label>Compare by<select value={mode} disabled={busy}
      onChange={e=>{setMode(e.target.value);setResult(null);setProblem('');}}><option value="books">Rate Books</option><option value="tables">Rate Tables</option></select></label>
      <fieldset disabled={busy} className="compare-grid">
        <CompareSide label="Baseline" books={catalog.books} book={left} setBook={value=>{setLeft(value);setBaselineTable(null);setManualTable(null);setResult(null);}}
          table={baselineTable} setTable={value=>{setBaselineTable(value);setManualTable(null);setResult(null);}} mode={mode} request={request}/>
        <CompareSide label="Comparison" books={catalog.books} book={right} setBook={value=>{setRight(value);setManualTable(null);setResult(null);}}
          table={comparisonTable} setTable={value=>{setManualTable(value??{});setResult(null);}} mode={mode} request={request}/>
      </fieldset>
      {currentMatch?.items.length===0&&<p className="muted" role="status">The comparison edition has no table with code {baselineCode}.</p>}
      {currentMatch?.items.length>1&&<p className="muted" role="status">Several tables match {baselineCode}. Choose the comparison table.</p>}
      {matchPath&&matchError&&<p className="notice" role="status">The matching table lookup failed. You can select a comparison table manually.</p>}
      {differentCodes&&<p className="notice" role="status">Different table codes selected: {baselineCode} and {comparisonTable.name}. You can still run this comparison.</p>}
      <button className="primary" disabled={busy||!first||!second||String(first)===String(second)}>{busy?'Comparing…':'Run comparison'}</button></form>
    {problem&&<p className="notice" role="alert">{problem}</p>}
    {result&&<section className="panel"><h2>Comparison results</h2>
      {mode==='tables'?<>
        <Table headers={['Metric','Baseline','Comparison']} rows={[
          ['Rate Table',result.left.table.name,result.right.table.name],['Edition',result.left.table.edition,result.right.table.edition],
          ['Exported rows',number(result.left.row_count),number(result.right.row_count)],
          ['Based on',result.left.based_on?<TableOrigin detail={result.left}/>:'—',
            result.right.based_on?<TableOrigin detail={result.right}/>:'—'],
          ['Source',result.left.table.path,result.right.table.path]]}/>
        {['added_rows','removed_rows'].map(key=><details key={key}><summary>{number(result[key].count)} {key.replace('_',' ')}</summary>
          {result[key].samples.map((row,i)=><pre key={i}>{JSON.stringify(row,null,2)}</pre>)}</details>)}
        {['added_columns','removed_columns','changed_columns'].map(key=><details key={key}><summary>{number(result[key].length)} {key.replace('_',' ')}</summary>
          {result[key].map(([kind,name])=><p key={kind+name}>{name} · {kind}</p>)}</details>)}
      </>:<>
        <p>{result.left.name} / edition {result.left.edition} compared with {result.right.name} / edition {result.right.edition}</p>
        {['added','removed','metadata_changed'].map(key=><details key={key}><summary>{number(result[key].length)} {key.replace('_',' ')}</summary>
          {result[key].map(([kind,name])=><p key={kind+name}>{name} · {kind}</p>)}</details>)}
      </>}
      <p className="muted">{result.scope}</p>
      <details><summary>Explain comparison <AiBadge/></summary>
        <RatingInvestigation request={request} Evidence={Evidence} title="Ask about these changes"
          path="/rating/compare/ask" scope={{kind:mode,left:Number(first),right:Number(second)}}
          initialQuestion="Summarize the changes and explain what someone reviewing this comparison should inspect."/>
      </details></section>}
  </>;
}

function restoreChat(key) {
  try {return JSON.parse(sessionStorage.getItem(key))||{};}
  catch {return {};}
}

export function Conversation({Evidence,Facts,Graph,initial,sourceTarget,sourceProject,clearSource,bookId,scopeKey}) {
  const key='guidewire.chat.'+(scopeKey||'workspace');
  const [saved]=useState(()=>restoreChat(key));
  const [query,setQuery]=useState(initial||''),[messages,setMessages]=useState(saved.messages||[]),[general,setGeneral]=useState(Boolean(saved.general));
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const [progress,setProgress]=useState(''),[copyStatus,setCopyStatus]=useState('');
  const [pendingSources,setPendingSources]=useState([]);
  const pending=useRef(null),composer=useRef(null);
  useEffect(()=>()=>{pending.current?.abort();pending.current=null;},[]);
  useEffect(()=>{if(initial)setQuery(initial);},[initial]);
  useEffect(()=>{if(sourceTarget)setGeneral(false);},[sourceTarget]);
  useEffect(()=>{
    try {
      sessionStorage.setItem(key,JSON.stringify({general,messages:messages.filter(item=>item.response).slice(-12)}));
    } catch {/* Chat remains available for the current view. */}
  },[key,general,messages]);
  async function send(raw, prior=messages) {
    const question=raw.trim();
    if(!question||pending.current)return;
    const history=prior.filter(item=>item.response).slice(-6).map(item=>({
      question:item.question.slice(0,1000),answer:[item.response.answer,item.response.explanation].filter(Boolean).join('\n').slice(0,1000),
      symbols:[...new Set((item.response.sources||[]).map(source=>source.symbol).filter(Boolean))]
        .slice(0,6).map(symbol=>symbol.slice(0,120))
    }));
    const controller=new AbortController();
    pending.current=controller;
    setBusy(true);setError('');setQuery('');setCopyStatus('');setProgress('Starting your reply…');
    setMessages([...prior,{question}]);
    try {
      const response=await streamReply({question,general,...(bookId&&{book_id:bookId}),
        ...(!general&&sourceTarget&&{target:sourceTarget}),
        ...(!general&&sourceProject&&{source_project:sourceProject}),...(history.length&&{history})},
        controller.signal,message=>{if(pending.current===controller)setProgress(message);},
        sources=>{if(pending.current===controller)setPendingSources(sources);});
      if(pending.current===controller)setMessages([...prior,{question,response}]);
    } catch(err){
      if(pending.current===controller){
        if(!controller.signal.aborted)setError(err.message);
        setQuery(question);setMessages(prior);
      }
    }finally{
      if(pending.current===controller){
        pending.current=null;setBusy(false);setProgress('');setPendingSources([]);
      }
    }
  }
  function ask(event) {
    event.preventDefault();
    void send(query);
  }
  async function copy(response) {
    try {
      await navigator.clipboard.writeText([response.answer,response.explanation,response.example?.code]
        .filter(Boolean).join('\n\n'));
      setCopyStatus('Copied');
    } catch {setCopyStatus('Copy unavailable');}
  }
  return <div className="chat-workspace">
    <div className="chat-tools">{!bookId&&<label>Answer mode<select value={general?'general':'repo'} disabled={busy}
      onChange={e=>{setGeneral(e.target.value==='general');setMessages([]);setError('');}}>
      <option value="repo">Indexed sources</option><option value="general">General AI</option></select></label>}
      <button disabled={busy} onClick={()=>{setMessages([]);setQuery('');setError('');clearSource?.();}}>New chat</button></div>
    {sourceTarget&&<p className="muted">Selected source or identifier · {sourceTarget}</p>}
    <div className="transcript" aria-live="polite">{messages.length?messages.map(({question,response},i)=>
      <div className="chat-turn" key={i}><p className="user-message">{question}</p>
        {response&&<article className="panel chat-answer"><div className="result-meta">{response.model&&<AiBadge/>}<span className="chip">{response.status.replaceAll('_',' ')}</span><span>{response.model}</span></div>
          {!!response.tools?.length&&<p className="muted">MCP tools used · {response.tools.join(', ')}</p>}
          {!!response.agents?.length&&<div className="result-meta" aria-label="Evidence specialists">{response.agents.map(agent=>
            <span className="chip" key={agent.name}>{agent.name} · {agent.sources} {agent.sources===1?'source':'sources'}</span>)}</div>}
          <ChatText text={response.answer}/>{response.explanation&&<><h3>Explanation</h3><ChatText text={response.explanation}/></>}
          {response.example&&<pre aria-label={response.example.language+' example'}><code>{response.example.code}</code></pre>}
          {response.inventory&&<Facts items={response.inventory.items}/>}
          {!!response.sources?.length&&<Evidence sources={response.sources}/>}
          {!!response.relationships?.edges?.length&&<Graph data={response.relationships}/>}
          {response.limitations&&<p className="muted">{response.limitations}</p>}
          {response.notices?.map(notice=><p key={notice} className="muted">{notice}</p>)}
          {i===messages.length-1&&!busy&&<div className="chat-answer-actions">
            <button type="button" onClick={()=>copy(response)}>{copyStatus||'Copy'}</button>
            <button type="button" onClick={()=>send(question,messages.slice(0,-1))}>Try again</button>
            <button type="button" onClick={()=>{
              setMessages(messages.slice(0,-1));setQuery(question);composer.current?.focus();
            }}>Edit question</button>
            <button type="button" onClick={()=>send('More details')}>More detail</button>
            <button type="button" onClick={()=>send('Give me an example')}>Show an example</button>
          </div>}
        </article>}</div>):<section className="panel chat-empty">
          {!bookId&&<h2>{general?'What would you like to ask?':'Ask a question about your PolicyCenter files'}</h2>}
          {!general&&<div className="suggestions">{(bookId?['How many Rate Tables are in this book?','How many exported rows?','Explain the rating logic for this book.']:['How many Rate Tables exist?','Find all Texas Rate Tables','Explain Rate Book matching']).map(item=>
            <button key={item} onClick={()=>setQuery(item)}>{item}</button>)}</div>}</section>}
      {busy&&<><p role="status" className="chat-progress">{progress}</p>
        {!!pendingSources.length&&<Evidence sources={pendingSources}/>}</>}</div>
    {error&&<p className="notice" role="alert">{error}</p>}
    <form className="panel composer" onSubmit={ask}><label>Your message<textarea ref={composer} rows={3} value={query} maxLength={4000}
      onChange={e=>setQuery(e.target.value)} onKeyDown={e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing)ask(e);}}/></label>
      {busy?<button type="button" className="primary ai-action ai-cancel" onClick={()=>pending.current?.abort()}>
        <span aria-hidden="true">■</span> Cancel request
      </button>:
        <button className="primary ai-action" disabled={!query.trim()}>Send <AiBadge/></button>}</form>
  </div>;
}
