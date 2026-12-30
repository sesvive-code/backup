import {useWorkspaceRevision} from '../../freshness';
import {useEffect, useRef, useState} from 'react';
import {api, scopeQuery, type Book, type Dataset, type RoutineCatalog, type RoutineDetail} from '../../api';

interface Props {
  dataset: Dataset;
  book: Book;
}

type SourceView = 'steps' | 'xml' | 'gosu' | 'excel';

function CodeBlock({title, text}: {title: string; text: string}) {
  const [feedback, setFeedback] = useState('');
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);

  async function copy() {
    clearTimeout(timer.current);
    try {
      if (!navigator.clipboard) throw new Error('Clipboard unavailable');
      await navigator.clipboard.writeText(text);
      setFeedback('Copied to clipboard.');
    } catch {
      setFeedback('Could not copy. Select the code below and copy it manually.');
    }
    timer.current = setTimeout(() => setFeedback(''), 4000);
  }

  return <section className="routine-code">
    <div className="routine-code-heading"><h3>{title}</h3><button type="button" onClick={copy} disabled={!text}>Copy code</button></div>
    {feedback && <p className="muted fine" role="status">{feedback}</p>}
    <pre>{text}</pre>
  </section>;
}

function Sources({detail, view}: {detail: RoutineDetail; view: SourceView}) {
  if (view === 'steps') return detail.routine.steps
    ? <CodeBlock title="Calculation steps" text={detail.routine.steps}/>
    : <p className="empty">No calculation steps are exported for this routine.</p>;
  if (view === 'xml') return detail.routine.xml
    ? <CodeBlock title="Exported XML definition" text={detail.routine.xml}/>
    : <p className="empty">No XML definition is available.</p>;
  if (view === 'gosu') return <>
    <p className="muted">{detail.source_notice || 'These files contain the routine identifier. A match may be a mapping or reference rather than the routine implementation.'}</p>
    {detail.rating_sources.length ? detail.rating_sources.map((source, index) => <section className="routine-source" key={source.file + index}>
      <p className="source">{source.file} · Matching lines: {source.lines.join(', ') || 'not specified'}</p>
      <CodeBlock title="Gosu reference" text={source.code}/>
    </section>) : <p className="empty">No matching Gosu references were found in the local rating source.</p>}
  </>;
  return <>
    <p className="muted">Instruction rows from the Excel export for this edition. Exported operand abbreviations are preserved.</p>
    {detail.workbook_routines.length ? detail.workbook_routines.map((source, index) => <section className="routine-source" key={source.file + source.sheet + index}>
      <p className="source">{source.file} · {source.sheet}!{source.range} · Edition {source.edition}</p>
      <CodeBlock title={source.routine || 'Excel routine instructions'} text={source.code}/>
    </section>) : <p className="empty">No Excel instruction export is available for this routine in edition {detail.edition}. The XML definition is available in the XML view.</p>}
  </>;
}

function Dependencies({detail}: {detail: RoutineDetail}) {
  return <section className="routine-dependencies" aria-label="Referenced rate tables">
    <h3>Referenced rate tables</h3>
    <p className="muted">Check the data behind the routine. Inherited rows identify their source edition.</p>
    {!detail.tables.length ? <p className="empty">No rate table references were exported for this routine.</p> : <div className="table-scroll">
      <table><thead><tr><th scope="col">Table</th><th scope="col">Availability</th><th scope="col">Rows</th><th scope="col">Parameters</th></tr></thead>
        <tbody>{detail.tables.map(table => <tr key={table.code}>
          <td><strong>{table.name || table.code}</strong><small className="routine-table-code">{table.code}</small>{table.source_file && <small className="routine-table-code">{table.source_file}</small>}</td>
          <td>{!table.available ? <span className="routine-unavailable">Missing from export</span> : table.inherited ? `Inherited · Edition ${table.source_edition}` : `Edition ${table.source_edition ?? detail.edition}`}</td>
          <td>{table.available ? table.row_count : '—'}</td>
          <td>{table.available ? table.parameters.map(parameter => `${parameter.name} (${parameter.kind})`).join(', ') || 'None' : 'Unavailable'}</td>
        </tr>)}</tbody></table>
    </div>}
  </section>;
}

export default function RateRoutines({dataset, book}: Props) {
 const catalogRevision=useWorkspaceRevision('catalog:'+dataset);
  const edition = book.edition;
  const bookId = book.book_id;
  const [search, setSearch] = useState('');
  const [catalog, setCatalog] = useState<RoutineCatalog>();
  const [catalogError, setCatalogError] = useState('');
  const [catalogRetry, setCatalogRetry] = useState(0);
  const [selected, setSelected] = useState('');
  const [loaded, setLoaded] = useState<{key: string; data: RoutineDetail}>();
  const [detailError, setDetailError] = useState('');
  const [detailRetry, setDetailRetry] = useState(0);
  const [view, setView] = useState<SourceView>('steps');

  useEffect(() => {
    const controller = new AbortController();
    setCatalog(undefined);
    setCatalogError('');
    setSelected('');
    api<RoutineCatalog>(`/routines?${scopeQuery(dataset,book)}`, {signal: controller.signal})
      .then(data => {if (!controller.signal.aborted) setCatalog(data);})
      .catch(error => {if (!controller.signal.aborted) setCatalogError((error as Error).message);});
    return () => controller.abort();
  }, [dataset, bookId, catalogRetry,catalogRevision]);

  const currentCatalog = catalog?.book_id === bookId ? catalog : undefined;
  const query = search.trim().toLowerCase();
  const routines = (currentCatalog?.routines || []).filter(routine => `${routine.code} ${routine.name}`.toLowerCase().includes(query));
  const selectedRoutine = routines.find(routine => routine.code === selected) || routines[0];
  const selectedCode = selectedRoutine?.code || '';
  const detailKey = `${dataset}:${bookId}:${selectedCode}`;
  const detail = loaded?.key === detailKey ? loaded.data : undefined;

  useEffect(() => {
    const controller = new AbortController();
    setLoaded(undefined);
    setDetailError('');
    setView('steps');
    if (selectedCode) {
      api<RoutineDetail>(`/routines/${encodeURIComponent(selectedCode)}?${scopeQuery(dataset,book)}`, {signal: controller.signal})
        .then(data => {if (!controller.signal.aborted) setLoaded({key: `${dataset}:${bookId}:${selectedCode}`, data});})
        .catch(error => {if (!controller.signal.aborted) setDetailError((error as Error).message);});
    }
    return () => controller.abort();
  }, [dataset, bookId, selectedCode, detailRetry,catalogRevision]);

  return <section className="routine-workspace" aria-labelledby="rate-routines-title">
    <header className="page-heading"><span className="eyebrow">Rate routine explorer</span><h1 id="rate-routines-title">Read every step of the rate.</h1><p>{book.name} · Edition {book.edition}. Inspect exported calculation routines and trace the rate tables they reference.</p></header>
    <div className="toolbar">
      <p className="muted routine-selected-name">{book.name} · Edition {book.edition}</p>
      <label className="grow">Find a routine<input type="search" value={search} onChange={event => setSearch(event.target.value)} placeholder="Search a name or code, such as Collision_PC_RR"/></label>
    </div>
    {catalogError ? <p className="notice" role="alert">{catalogError} <button type="button" onClick={() => setCatalogRetry(value => value + 1)}>Retry routines</button></p>
      : !currentCatalog ? <p className="empty" role="status">Loading routines for edition {edition}…</p>
      : <>
        <div className="routine-catalog-status"><p className="muted" role="status">{routines.length} of {currentCatalog.routines.length} routines · Edition {edition} · {currentCatalog.status}</p><span className="source">{currentCatalog.source_file}</span></div>
        {!routines.length ? <div className="panel"><p className="empty">{currentCatalog.routines.length ? 'No routines match this search. Try a different name or code.' : 'No calculation routines were exported in this edition.'}</p>{search && <button type="button" onClick={() => setSearch('')}>Clear search</button>}</div>
          : <div className="explorer-grid routine-grid">
            <aside className="item-list routine-list" aria-label="Calculation routines">{routines.map(routine => <button type="button" key={routine.code} aria-pressed={routine.code === selectedCode} onClick={() => {if (routine.code === selectedCode) {if (detailError) setDetailRetry(value => value + 1);} else {setSelected(routine.code); setDetailError('');}}}><span>{routine.name}</span><small>{routine.code}</small><span className="routine-list-counts">{routine.step_count} steps · {routine.table_count} tables</span></button>)}</aside>
            <article className="panel detail routine-detail" aria-busy={!detail && !detailError}>
              {detailError ? <p className="notice" role="alert">{detailError} <button type="button" onClick={() => setDetailRetry(value => value + 1)}>Retry routine</button></p>
                : !detail ? <p className="empty" role="status">Loading {selectedCode}…</p>
                : <>
                  <header className="routine-detail-heading"><span className="eyebrow">Calculation routine</span><h2>{detail.routine.name}</h2><code>{detail.routine.code}</code><p><span className="badge">Edition {detail.edition} · {detail.status}</span><span className="muted routine-effective">Effective {detail.effective || 'not specified'}</span></p><p className="source">{detail.routine.source_file || detail.source_file}</p></header>
                  {detail.notices?.map((notice, index) => <p className="notice" role="alert" key={index}>{notice}</p>)}
                  <div className="routine-summary"><span><strong>{detail.routine.step_count}</strong> calculation steps</span><span><strong>{detail.routine.tables.length}</strong> referenced tables</span></div>
                  <div className="tabs routine-tabs" role="group" aria-label="Routine source view">{([
                    ['steps', 'Calculation steps'], ['xml', 'XML definition'], ['gosu', `Gosu references (${detail.rating_sources.length})`], ['excel', `Excel instructions (${detail.workbook_routines.length})`]
                  ] as [SourceView, string][]).map(([key, label]) => <button type="button" key={key} aria-pressed={view === key} onClick={() => setView(key)}>{label}</button>)}</div>
                  <Sources key={detailKey + view} detail={detail} view={view}/>
                  <Dependencies detail={detail}/>
                </>}
            </article>
          </div>}
      </>}
  </section>;
}
