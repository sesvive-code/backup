import {useWorkspaceRevision} from '../freshness';
import {useEffect, useId, useRef, useState} from 'react';
import {api, type Book, type Dataset} from '../api';

interface Props {dataset:Dataset;value?:Book;onChange:(book:Book)=>void;label?:string;excludeId?:string}

/** Bounded server search: never mounts the entire catalog as option nodes. */
export default function BookPicker({dataset,value,onChange,label='Find a ratebook',excludeId}:Props) {
 const catalogRevision=useWorkspaceRevision('catalog:'+dataset);
 const id=useId();const trigger=useRef<HTMLButtonElement>(null);
 function close(){setOpen(false);trigger.current?.focus()}
 const [query,setQuery]=useState(''),[open,setOpen]=useState(false),[options,setOptions]=useState<Book[]>([]),[total,setTotal]=useState(0),[loading,setLoading]=useState(false),[error,setError]=useState(''),[retry,setRetry]=useState(0);
 useEffect(()=>{
  if(!open)return;
  const c=new AbortController();setLoading(true);setError('');setOptions([]);
  const timer=setTimeout(()=>{api<{books:Book[];total:number}>(`/catalog/options?${new URLSearchParams({dataset,q:query,limit:'30'})}`,{signal:c.signal}).then(data=>{if(!c.signal.aborted){setOptions(data.books);setTotal(data.total);setLoading(false)}}).catch(e=>{if(!c.signal.aborted){setError((e as Error).message);setLoading(false)}})},200);
  return()=>{clearTimeout(timer);c.abort()};
 },[dataset,query,open,retry,catalogRevision]);
 return <div className="book-picker" onKeyDown={event=>{if(event.key==='Escape'&&open){event.preventDefault();close()}}}>
  <label htmlFor={open?id+'-search':id}>{label}</label>
  <div className="book-picker-current"><span>{value?<><strong>{value.name}</strong><small>{value.code} · Edition {value.edition} · {value.status}</small></>:<span className="muted">Choose a ratebook</span>}</span><button ref={trigger} id={id} type="button" aria-label={`Change ${label.toLowerCase()}`} aria-expanded={open} aria-controls={id+'-panel'} onClick={()=>setOpen(v=>!v)}>{open?'Close':'Change'}</button></div>
  {open&&<div className="book-picker-panel" id={id+'-panel'}>
   <input id={id+'-search'} type="search" maxLength={200} autoFocus value={query} onChange={e=>setQuery(e.target.value)} placeholder="Search name, code or file…"/>
   {loading?<p role="status" className="picker-status">Searching catalog…</p>:error?<p role="alert" className="notice">{error} <button type="button" onClick={()=>setRetry(n=>n+1)}>Retry</button></p>:<>
    <p className="picker-status muted">{Math.min(options.length,30)} shown of {total} matches. Refine your search for more.</p>
    <div className="book-picker-options" aria-label="Matching ratebooks">{options.filter(b=>b.book_id!==excludeId).map(book=><button type="button" key={book.book_id} aria-pressed={value?.book_id===book.book_id} onClick={()=>{onChange(book);close();setQuery('')}}><strong>{book.name}</strong><small>{book.code} · Edition {book.edition} · {book.status}</small></button>)}{!options.filter(b=>b.book_id!==excludeId).length&&<p className="picker-status">No matching ratebooks. Try another name or code.</p>}</div>
   </>}
  </div>}
 </div>
}
