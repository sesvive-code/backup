import {useState} from 'react';
import AiBadge from './AiBadge';
import {receiptMessages} from './RateBookSync';
import {Sources} from './ChangeImpact';
import {Table,useLoad} from './workspace';

const tabs = {scenarios:'Rating Test Scenarios', validate:'Validation Results', preview:'Sync Preview', execute:'Sample Test Results'};
const family = item => JSON.stringify([item.name,item.product,item.jurisdiction]);
const displayName = name => name.split('_').map(word => word === 'rtm' || word.length === 2 ? word.toUpperCase() : word.charAt(0).toUpperCase()+word.slice(1)).join(' ');
const operation = {added:'Insert',updated:'Update',removed:'Remove'};

function Values({values}) {
  const entries=Object.entries(values||{});
  return entries.length ? <dl className="review-values">{entries.map(([name,value])=>
    <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl> : '—';
}

export default function ValidateSync({request}) {
  const [catalog,catalogError]=useLoad(request,'/ratebook-sync');
  const [targets,targetError]=useLoad(request,'/rating/validation/targets');
  const [book,setBook]=useState(''), [edition,setEdition]=useState(''), [comparison,setComparison]=useState('');
  const [target,setTarget]=useState(''), [receipt,setReceipt]=useState('');
  const [syncReceipt,setSyncReceipt]=useState(null), [syncRevision,setSyncRevision]=useState(0);
  const [receipts,receiptError]=useLoad(request,target?'/ratebook-sync/receipts':null,syncRevision);
  const [tab,setTab]=useState('validate'), [results,setResults]=useState({});
  const [pending,setPending]=useState(''), [error,setError]=useState('');
  const books=catalog?.items||[];
  const families=[...new Map(books.map(item=>[family(item),item])).values()];
  const editions=books.filter(item=>family(item)===book);
  const received=(receipts?.items||[]).filter(item=>family(item)===book);
  const mapped=targets?.items.find(item=>item.id===target)?.mapped;
  const baseline=received.find(item=>item.id===receipt);
  const data=results[tab];
  const selectionsBusy=!!pending;

  function reset(action) {
    action();
    setResults({});
    setSyncReceipt(null);
    setError('');
  }

  async function run(action) {
    setTab(action);
    setPending(action);
    setError('');
    setResults(previous=>({...previous,[action]:null}));
    try {
      const data=await request('/rating/validation/'+action,{
        edition:Number(edition),comparison:comparison?Number(comparison):null,
        target:target||null,receipt:baseline?.id||null,
      });
      setResults(previous=>({...previous,[action]:data}));
    } catch(reason) {
      setError(reason.message);
    } finally {
      setPending('');
    }
  }

  async function sync() {
    setPending('sync');
    setError('');
    setSyncReceipt(null);
    try {
      setSyncReceipt(await request('/ratebook-sync/'+encodeURIComponent(edition),{}));
      setSyncRevision(value=>value+1);
      setResults(previous=>({...previous,preview:null}));
    } catch(reason) {
      setError(reason.message);
    } finally {
      setPending('');
    }
  }

  function refs(items) { return <Sources items={items} request={request}/>; }
  return <section className="validation-desk">
    <header className="desk-heading validation-heading">
      <div><h1>Validate &amp; Sync</h1><p>Validate, test, and sync the ratebook to the destination.</p></div>
      <label><span className="validation-sr-only">Ratebook edition</span>
        <select value={edition} disabled={selectionsBusy} onChange={event=>reset(()=>{
          const item=books.find(item=>String(item.id)===event.target.value);
          setBook(item?family(item):'');setEdition(event.target.value);setComparison('');setReceipt('');
        })}>
          <option value="">Select a ratebook edition</option>
          {families.map(item=><optgroup key={family(item)} label={displayName(item.name)+(item.jurisdiction?' / '+item.jurisdiction:'')}>
            {books.filter(entry=>family(entry)===family(item)).map(entry=><option key={entry.id} value={entry.id}>
              {displayName(entry.name)}{entry.jurisdiction?' / '+entry.jurisdiction:''} / Edition {entry.edition}
            </option>)}
          </optgroup>)}
        </select>
      </label>
    </header>
    <div className="desk-toolstrip validation-actions">
      <button type="button" className="primary ai-action" disabled={!edition||selectionsBusy} onClick={()=>run('scenarios')}>
        Generate rating test scenarios <AiBadge/>
      </button>
      <button type="button" className="primary" disabled={!edition||selectionsBusy} onClick={()=>run('validate')}><span aria-hidden="true">&#9654;</span> Run Validation</button>
      <button type="button" className="primary" disabled={!edition||!mapped||!baseline||selectionsBusy} onClick={()=>run('preview')}><span aria-hidden="true">&#9654;</span> Dry Run</button>
      <button type="button" className="primary" disabled={!edition||selectionsBusy} onClick={()=>run('execute')}>Run sample tests</button>
      <button type="button" className="primary" disabled={!edition||selectionsBusy} onClick={sync}>
        <span aria-hidden="true">&#8635;</span> {pending==='sync'?'Syncing to Destination...':'Sync to Destination'}
      </button>
    </div>
    <div className="validation-scope">
      <label>Target System<select value={target} disabled={selectionsBusy} onChange={event=>reset(()=>{
        setTarget(event.target.value);setReceipt('');
      })}><option value="">No target</option>
        {targets?.items.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      {editions.length>1&&<label>Comparison edition<select value={comparison} disabled={!edition||selectionsBusy}
        onChange={event=>reset(()=>setComparison(event.target.value))}>
        <option value="">No comparison</option>
        {editions.filter(item=>String(item.id)!==edition).map(item=><option key={item.id} value={item.id}>
          {item.edition} · {item.effective||item.status}
        </option>)}
      </select></label>}
      {target&&mapped&&<label>Received target baseline<select value={receipt} disabled={selectionsBusy}
        onChange={event=>reset(()=>setReceipt(event.target.value))}>
        <option value="">Select a received export</option>
        {received.map(item=><option key={item.id} value={item.id}>Edition {item.edition} · {item.synced_at} UTC</option>)}
      </select></label>}
    </div>
    {target&&!mapped&&<p className="notice">Dry run requires saved destination table and field mappings.</p>}
    {target&&mapped&&book&&receipts&&!received.length&&<p className="notice">No received export matches this ratebook. Dry run requires a target baseline.</p>}
    {(catalogError||targetError||receiptError)&&<p role="alert">{catalogError||targetError||receiptError}</p>}
    <div className="desk-tabs" role="group" aria-label="Review results">
      {['validate','preview','scenarios','execute'].map(key=>[key,tabs[key]]).map(([key,label])=><button key={key} type="button" aria-pressed={key===tab}
        disabled={selectionsBusy} onClick={()=>setTab(key)}>{label}</button>)}
    </div>
    {(pending||error)&&<p role={error?'alert':'status'}>{error||'Running '+tabs[pending].toLowerCase()+'…'}</p>}
    {syncReceipt&&<p role="status">{receiptMessages[syncReceipt.result]}</p>}
    {!pending&&!error&&!data&&<p className="muted">Select an edition and run the action to see {tabs[tab].toLowerCase()}.</p>}
    {tab==='scenarios'&&data&&<>
      <p className="muted">{data.planner==='ollama'?'Ollama prioritized these export-backed cases.':'Scenarios were prioritized from the export.'} Status describes the expected value.</p>
      {!data.items.length?<p>No complete exported inputs and factors were available for concrete test cases.</p>:
      <Table headers={['Scenario','Ratebook evidence','Inputs','Expected value and check','Status']} rows={data.items.map(item=>[
        <><strong>{item.name}</strong><p>{item.why}</p></>,
        <><strong>{item.table}</strong>{item.routines.length>0&&<p>{item.routines.join(', ')}</p>}
          {!!Object.keys(item.coverage).length&&<Values values={item.coverage}/>}
          {refs(item.sources)}</>,
        <Values values={item.inputs}/>,
        <><Values values={item.expected}/><p>{item.check}</p></>,
        <span className={'desk-status '+(item.verified?'parsed':'')}>{item.verified?'Verified Expected Value':'Needs Verification'}</span>,
      ])}/>}
    </>}
    {tab==='validate'&&data&&<div className="validation-summary" aria-label="Validation finding counts">
      {[['Error','Errors','!'],['Warning','Warnings','\u25b2'],['Info','Info','i']].map(([severity,label,icon])=>{
        const count=data.items.filter(item=>item.severity===severity).length;
        const clear=severity==='Error'&&!count;
        return <div key={severity} className={'validation-count '+(clear?'clear':severity.toLowerCase())}>
          <span aria-hidden="true">{clear?'\u2713':icon}</span> {label} <strong>{count}</strong>
        </div>;
      })}
    </div>}
    {tab==='validate'&&data&&(data.items.length?
      <Table headers={['Severity','Affected record','Finding','Source']} rows={data.items.map(item=>[
        <span className={'validation-count '+item.severity.toLowerCase()}>{item.severity}</span>,item.record,item.message,refs(item.sources)
      ])}/>:<p>No findings in the exported rows and references checked.</p>)}
    {tab==='execute'&&data&&<>
      <p className="muted">Runs sample inputs against the selected export. Results cover table lookups. Premium, fallback, and edition selection require a PolicyCenter rating trace.</p>
      {data.items.length ? <Table headers={['Scenario','Sample inputs','Expected factor','Actual factor','Result']} rows={data.items.map(item=>[
        <><strong>{item.name}</strong><p>{item.table}</p></>, <Values values={item.inputs}/>,
        <><Values values={item.expected}/>{refs(item.sources)}</>,
        <><Values values={item.actual}/>{refs(item.actual_sources)}</>,
        <><span className={'validation-count '+(item.result==='Pass'?'clear':item.result==='Fail'?'error':'warning')}>{item.result}</span><p>{item.execution_note}</p></>,
      ])}/> : <p>No usable sample inputs were available in this export.</p>}
    </>}
    {tab==='preview'&&data&&<>
      <p>Compared with received edition {data.baseline}. {data.operations.length} mapped operations and {data.skipped.length} skipped rows.</p>
      <Table headers={['Action','Table','Previous values','Proposed values','Evidence']} rows={data.operations.map(item=>[
        operation[item.operation],item.table,<Values values={item.before}/>,<Values values={item.after}/>,refs(item.sources)
      ])}/>
      {!!data.skipped.length&&<><h3>Skipped rows</h3><Table headers={['Action','Source table','Previous values','Proposed values','Reason','Evidence']}
        rows={data.skipped.map(item=>[operation[item.operation],item.table,<Values values={item.before}/>,
          <Values values={item.after}/>,item.reason,refs(item.sources)])}/></>}
      {!!data.gaps.length&&<><h3>Mapping and comparison gaps</h3><Table headers={['Table','Reason','Evidence']}
        rows={data.gaps.map(item=>[item.table,item.reason,refs(item.sources)])}/></>}
    </>}
  </section>;
}
