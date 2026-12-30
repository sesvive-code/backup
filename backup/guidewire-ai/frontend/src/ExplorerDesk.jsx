import {useState} from 'react';
import AiBadge from './AiBadge';
import PremiumCalculator from './PremiumCalculator';
import {BookCatalog,BookSummary,SearchSelect,bookLabel,tableLabel} from './ExplorerControls';
import {Table,RoutineCode,RatingInvestigation,TableOrigin,useLoad} from './workspace';

const n=value=>(value??0).toLocaleString();

export default function ExplorerDesk({request,Evidence,routines=false,compare,initial,openRoutine}) {
  const [catalog,error]=useLoad(request,'/rating/dashboard');
  const [book,setBook]=useState(initial?.book||'');
  const currentBook=catalog?.books.find(item=>String(item.id)===book);
  return <>
    <header className="desk-heading desk-heading-select">
      <div><h1>{routines?'Routine Analysis':'Ratebook Explorer'}</h1></div>
      {!!catalog?.books.length&&<SearchSelect label="Rate Book" items={catalog.books} value={book} format={bookLabel}
        onChange={setBook} clearLabel="Back to all editions"/>}
    </header>
    {error&&<p className="notice" role="alert">{error}</p>}
    {!catalog&&!error&&<p role="status">Loading indexed editions…</p>}
    {catalog&&<div hidden={!!book}><BookCatalog books={catalog.books} onSelect={setBook}/></div>}
    {currentBook&&<Edition key={book} {...{request,Evidence,routines,compare,openRoutine,book,currentBook}}
      initialRoutine={book===initial?.book?initial.routine:''}/>}
  </>;
}

function Edition({request,Evidence,routines,compare,openRoutine,book,currentBook,initialRoutine}) {
  const [selection,setSelection]=useState(initialRoutine),[tab,setTab]=useState('tables');
  const [offset,setOffset]=useState(0),[view,setView]=useState('logic'),[investigation,setInvestigation]=useState(null);
  const [books,insightsError]=useLoad(request,'/rating/books/'+book+'/insights');
  const showingRoutines=routines||tab==='routines';
  const routine=showingRoutines?(books?.routines.find(item=>String(item.id)===selection)||(routines?books?.routines[0]:null)):null;
  const selectedTable=showingRoutines?null:books?.tables.find(item=>String(item.id)===selection);
  const selected=showingRoutines?routine:selectedTable;
  const detailPath=routines&&routine?'/rating/routines/'+routine.id:
    selectedTable?'/rating/tables/'+selectedTable.id+'?offset='+offset:null;
  const [detail,detailError]=useLoad(request,detailPath);
  function select(value){setSelection(value);setOffset(0);setView('logic');setInvestigation(null);}
  function explain(line,question){setInvestigation({book,id:selected.id,line,question});}
  if(insightsError)return <p className="notice" role="alert">{insightsError}</p>;
  if(!books)return <p role="status">Loading edition summary…</p>;
  const items=showingRoutines?books.routines:books.tables;
  return <>
      {!routines&&<BookSummary data={books} book={currentBook} tab={tab}
        setTab={value=>{if(value!==tab){setTab(value);select('');}}}/>}
      {items.length>0?<div className="panel desk-toolstrip">
        <SearchSelect key={showingRoutines} label={showingRoutines?'Rate Routine':'Rate Table'}
          items={items} value={selected?String(selected.id):''} format={showingRoutines?undefined:tableLabel} onChange={select}/>
        {!routines&&routine&&<button type="button" className="primary" onClick={()=>openRoutine({book,routine:String(routine.id)})}>
          Open in Routine Analysis</button>}
        {(routines?routine:selectedTable)&&<button type="button" className="primary ai-action" onClick={()=>explain(null,routines
          ?'Explain this routine and how it contributes to rating.'
          :'Explain how this table matches inputs and returns factors.')}>{routines?'Explain this routine':'Explain this rating table'} <AiBadge/></button>}
      </div>:<p className="muted">No {showingRoutines?'rate routines':'rate tables'} in this export.</p>}
      {routines&&routine&&<PremiumCalculator key={routine.id} request={request} book={book} routine={routine}/>}
      {detailError&&<p className="notice" role="alert">{detailError}</p>}
      {detailPath&&!detail&&!detailError&&<p role="status">Loading indexed details…</p>}
      {routines&&routine&&detail?.routine?.id===routine.id&&<div className="desk-two-column">
        <section className="panel"><h2>Routine steps ({routine.name})</h2>
          <RoutineCode data={detail} view={view} setView={setView} onExplain={explain}/>
        </section>
        <section className="panel"><h2>Rating trace</h2>
          <p className="muted">Dependencies recorded in the selected XML export.</p>
          <Table headers={['Referenced table','XML line','Resolution']} rows={routine.tables.map(table=>[
            table.name,table.line,table.id?'In export':'Unresolved',
          ])}/>
          <dl className="scope"><div><dt>Parameter set</dt><dd>{detail.parameter_set||'—'}</dd></div>
            <div><dt>Gosu function signatures</dt><dd>{detail.gosu.length}</dd></div></dl>
          {detail.gosu_error&&<p className="notice">{detail.gosu_error}</p>}
        </section>
      </div>}
      {!routines&&selectedTable&&detail?.table?.id===selectedTable.id&&<section className="panel">
        <div className="section-heading"><h2>{detail.table.name}</h2>
          <button type="button" className="primary" onClick={()=>compare({book,table:String(detail.table.id),code:detail.table.name})}>Compare table</button></div>
        <p className="muted">{n(detail.row_count)} direct rows · XML line {detail.table.line}</p>
        <TableOrigin detail={detail}/>
        <Table headers={['XML line',...detail.columns.map(item=>item.name)]} rows={detail.rows.map(row=>[
          row.line,...detail.columns.map(column=>row.values[column.physical]),
        ])}/>
        <div className="actions"><button disabled={!offset} onClick={()=>setOffset(offset-25)}>Previous</button>
          <button disabled={offset+25>=detail.row_count} onClick={()=>setOffset(offset+25)}>Next</button></div>
        <details><summary>Columns and match operations</summary><Table headers={['Column','Role','Match operation','Type']} rows={detail.columns.map(item=>[
          item.name,item.role,item.match,item.type,
        ])}/></details>
      </section>}
      {selected&&investigation?.book===book&&investigation.id===selected.id&&<RatingInvestigation
        key={selected.id+':'+(investigation.line||0)} request={request} Evidence={Evidence} initialQuestion={investigation.question}
        scope={routines?{book_id:Number(book),routine_id:selected.id,xml_line:investigation.line||undefined}:
          {book_id:Number(book),table_id:selected.id}}/>}

  </>;
}
