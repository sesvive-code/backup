import {useEffect,useState} from 'react';
import AiBadge from './AiBadge';
import {Table,useLoad} from './workspace';
import ValidateSync from './ValidateSync';

export function IndexedSources({request,version}) {
  const [query,setQuery]=useState(''),[items,setItems]=useState([]),[message,setMessage]=useState('Loading sources…');
  const [highlights,setHighlights]=useState([]);
  useEffect(()=>{
    let active=true;
    request('/ingestion/sources?q='+encodeURIComponent(query)).then(result=>{
      if(active){setItems(result.items);setHighlights(result.highlights||[]);setMessage(result.items.length?'':'No matching indexed sources.');}
    }).catch(error=>{if(active){setItems([]);setMessage(error.message);}});
    return ()=>{active=false;};
  },[request,query,version]);
  return <><div className="desk-source-cards">{highlights.map(item=><article className="panel" key={item.label}>
    <p className="desk-source-type">{item.label}</p>
    <strong>{item.path?.split('/').at(-1)||'No indexed source'}</strong>
    {item.status&&<p><span className={'desk-status '+item.status}>{item.status==='parsed'?'Indexed':item.status}</span></p>}
    {item.chunks!==undefined&&<p className="muted">{item.chunks.toLocaleString()} chunks</p>}
  </article>)}</div><section className="panel"><h2>Indexed sources</h2>
    <label>Search documents and source files<input type="search" maxLength={200} value={query} onChange={event=>setQuery(event.target.value)}/></label>
    {message&&<p role="status">{message}</p>}
    {!!items.length&&<div className="data-scroll"><table><thead><tr><th>Document</th><th>Project</th><th>Type</th><th>Chunks</th><th>Status</th></tr></thead>
      <tbody>{items.map(item=><tr key={item.project+'/'+item.path}>
        <td>{item.path}</td><td>{item.project}</td><td>{item.extension}</td><td>{item.chunks.toLocaleString()}</td>
        <td><span className={'desk-status '+item.status}>{item.status==='parsed'?'Indexed':item.status}</span></td>
      </tr>)}</tbody></table></div>}
  </section></>;
}

export function SyncReview({request,history=false,onAsk}) {
  return history ? <SyncHistory request={request} onAsk={onAsk}/> : <ValidateSync request={request}/>;
}

function SyncHistory({request,onAsk}) {
  const [data,message]=useLoad(request,'/ratebook-sync/receipts');
  const [selection,setSelection]=useState('');
    const receipts=[...(data?.items||[])].sort((a,b)=>b.synced_at.localeCompare(a.synced_at));
    const chosen=receipts.find(item=>item.id===selection)||receipts[0];
    return <>
      <div className="desk-toolstrip">
        <button type="button" className="primary ai-action" onClick={()=>onAsk(
          'Help me diagnose a Rate Book sync issue. Ask me for the edition and the error message.'
        )}>Diagnose a sync issue <AiBadge/></button>
      </div>
      <div className="desk-two-column">
        <section className="panel"><h2>Recent sync receipts</h2>
          {message&&<p role="status">{message}</p>}
          {data&&!receipts.length&&<p>No received Rate Books.</p>}
          {!!receipts.length&&<Table headers={['Rate Book','Edition','Sync time (UTC)','Status']} rows={receipts.map(item=>[
            <button type="button" className="library-link" aria-pressed={chosen.id===item.id} onClick={()=>setSelection(item.id)}>{item.name}</button>,
            item.edition,item.synced_at,<span className="desk-status parsed">Received</span>,
          ])}/>}
        </section>
        <section className="panel"><h2>Receipt details</h2>
          {chosen?<dl className="scope">{[['Rate Book',chosen.name],['Edition',chosen.edition],['Jurisdiction',chosen.jurisdiction],
            ['Source',chosen.path],['Received (UTC)',chosen.synced_at]].map(([label,value])=>
            <div key={label}><dt>{label}</dt><dd>{value||'—'}</dd></div>)}</dl>:<p>Select a receipt.</p>}
        </section>
      </div>
    </>;
}
