import {useRef,useState} from 'react';
import {Table} from './workspace';

export const bookName=book=>book.attrs.BookName||book.name;
const bookCode=book=>book.attrs.BookCode||book.name;
const policyLine=book=>book.attrs.PolicyLine||book.product;
export const bookLabel=book=>[bookName(book),bookCode(book),book.jurisdiction,book.edition&&'Edition '+book.edition].filter(Boolean).join(' · ');
export const tableLabel=table=>table.name+(table.based_on
  ?table.rows?' · Direct rows and base-table reference':' · Inherited base-table reference':'');
const itemLabel=item=>item.name;
const includes=(value,query)=>String(value??'').toLowerCase().includes(query.trim().toLowerCase());
const filters=[['Policy Line',policyLine],['Jurisdiction',book=>book.jurisdiction],
  ['Edition',book=>book.edition],['Status',book=>book.status]];
const PAGE_SIZE=15;

export function SearchSelect({label,items,value,onChange,format=itemLabel,clearLabel}) {
  const [query,setQuery]=useState('');
  const popup=useRef(null),summary=useRef(null),search=useRef(null);
  const selected=items.find(item=>String(item.id)===value);
  const options=items.filter(item=>includes(format(item),query));
  function close() {
    summary.current.focus();
    popup.current.open=false;
  }
  function choose(id) {
    setQuery('');
    close();
    onChange(id);
  }
  return <details className="desk-picker" ref={popup} onToggle={event=>{
    if(event.currentTarget.open)search.current.focus();
  }} onKeyDown={event=>{
    if(event.key==='Escape'&&popup.current.open){event.preventDefault();close();}
  }} onBlur={event=>{
    if(!event.currentTarget.contains(event.relatedTarget))popup.current.open=false;
  }}>
    <summary ref={summary}>{label}<span>{selected?format(selected):'Select '+label}</span></summary>
    <div className="desk-picker-menu">
      <label>Search {label}<input ref={search} type="search" value={query} onChange={event=>setQuery(event.target.value)}/></label>
      <ul aria-label={label+' options'}>
        {clearLabel&&selected&&<li><button type="button" onClick={()=>choose('')}>{clearLabel}</button></li>}
        {options.map(item=><li key={item.id}><button type="button" aria-pressed={item.id===selected?.id}
          onClick={()=>choose(String(item.id))}>{format(item)}</button></li>)}
      </ul>
      {!options.length&&<p role="status">No matches</p>}
    </div>
  </details>;
}

export function BookCatalog({books,onSelect}) {
  const [query,setQuery]=useState(''),[values,setValues]=useState({}),[page,setPage]=useState(0);
  const filtered=books.filter(book=>(includes(bookName(book),query)||includes(bookCode(book),query))&&
    filters.every(([label,read])=>!values[label]||String(read(book))===values[label]));
  const start=page*PAGE_SIZE;
  return <section className="panel">
    <h2>Rate Book editions</h2>
    <div className="filters">
      <label>Search name or code<input type="search" value={query} onChange={event=>{setQuery(event.target.value);setPage(0);}}/></label>
      {filters.map(([label,read])=><label key={label}>{label}<select value={values[label]||''} onChange={event=>{
        setValues({...values,[label]:event.target.value});setPage(0);
      }}>
        <option value="">All</option>
        {[...new Set(books.map(read).filter(Boolean).map(String))].sort((a,b)=>a.localeCompare(b,undefined,{numeric:true}))
          .map(value=><option key={value}>{value}</option>)}
      </select></label>)}
    </div>
    <p role="status">{books.length.toLocaleString()} total editions · {filtered.length.toLocaleString()} matching
      {filtered.length>0&&' · Showing '+(start+1)+'–'+Math.min(start+PAGE_SIZE,filtered.length)}</p>
    {filtered.length?<Table headers={['Rate Book','Code',...filters.map(([label])=>label)]}
      rows={filtered.slice(start,start+PAGE_SIZE).map(book=>[
        <button type="button" className="library-link" onClick={()=>onSelect(String(book.id))}>{bookName(book)}</button>,
        bookCode(book),...filters.map(([,read])=>read(book)||'—'),
      ])}/>:<p>No ratebooks match your search and filters.</p>}
    <div className="actions" aria-label="Rate Book pages">
      <button type="button" disabled={!page} onClick={()=>setPage(page-1)}>Previous</button>
      <button type="button" disabled={start+PAGE_SIZE>=filtered.length} onClick={()=>setPage(page+1)}>Next</button>
    </div>
  </section>;
}

export function BookSummary({data,book,tab,setTab}) {
  const metadata=data.metadata;
  const values=[['Code',metadata.BookCode||bookCode(book)],['Policy Line',metadata.PolicyLine||policyLine(book)],
    ['Jurisdiction',metadata.BookJurisdiction||book.jurisdiction],['Edition',metadata.BookEdition||book.edition],
    ['Status',metadata.Status||book.status],['Effective Date',metadata.EffectiveDate||book.effective],
    ['Renewal Date',metadata.RenewalEffectiveDate||metadata.RenewalDate]];
  return <section className="panel" aria-label="Rate Book summary">
    <h2>{metadata.BookName||bookName(book)}</h2>
    <dl className="book-metadata">{values.map(([label,value])=><div key={label}><dt>{label}</dt><dd>{value||'—'}</dd></div>)}</dl>
    <div className="desk-tabs" role="group" aria-label="Rate Book contents">
      <button type="button" aria-pressed={tab==='tables'} onClick={()=>setTab('tables')}>Rate Tables ({data.tables.length})</button>
      <button type="button" aria-pressed={tab==='routines'} onClick={()=>setTab('routines')}>Rate Routines ({data.routines.length})</button>
    </div>
    <p className="muted">{tab==='tables'
      ?(data.tables.length-data.review.based_on)+' direct-only · '+data.review.based_on+' with base-table references'
      :data.routines.length+' routines included in this export'}</p>
  </section>;
}
