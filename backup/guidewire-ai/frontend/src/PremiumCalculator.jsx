import {useState} from 'react';
import {useLoad} from './workspace';

const factorValue = new Intl.NumberFormat('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 20});
const exactOperations = new Set(['exact', 'ExactMatchOpDef']);

function EstimateForm({request, book, detail}) {
  const inputs = detail.columns.filter(column => column.role === 'Parameter');
  const factors = detail.columns.filter(column => column.role === 'Factor' && column.physical);
  const [values, setValues] = useState(() => inputs.map(() => ''));
  const [factor, setFactor] = useState(factors.length === 1 ? factors[0].physical : '');
  const [multiplier, setMultiplier] = useState('1');
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const sample = detail.rows.find(row => Number(row.values[factor]) > 0) || detail.rows[0];

  async function calculate(event) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    setResult(null);
    try {
      setResult(await request('/rating/tables/' + detail.table.id + '/estimate', {
        book_id: Number(book), inputs: values, factor_column: factor, multiplier,
      }));
    } catch (reason) {
      setError(reason.message);
    } finally {
      setBusy(false);
    }
  }

  if (detail.based_on || !detail.definition_found || !factors.length ||
      inputs.some(column => !column.physical || !exactOperations.has(column.match.split(':').at(-1)))) {
    return <p className="notice">This lookup requires an exported table definition, a factor column, and exact-match inputs.</p>;
  }

  return <div className="desk-two-column">
    <form onSubmit={calculate} onChange={() => {setResult(null); setError('');}}>
      <fieldset className="premium-fields" disabled={busy}>
        <legend>Enter your rating inputs</legend>
        {inputs.map((column, index) => <label key={index}>{column.name || column.physical}
          <input value={values[index]} onChange={event => {
            const value = event.target.value;
            setValues(current => current.map((entry, position) => position === index ? value : entry));
          }}/>
        </label>)}
        <label>Factor column
          <select required value={factor} onChange={event => setFactor(event.target.value)}>
            <option value="">Choose a column</option>
            {factors.map(column => <option key={column.physical} value={column.physical}>{column.name || column.physical}</option>)}
          </select>
        </label>
        <label>Adjustment multiplier<input type="number" min="0" max="1000" step="0.00000001" required
          value={multiplier} onChange={event => setMultiplier(event.target.value)}/></label>
        <div className="actions">
          <button className="primary" type="submit">{busy ? 'Calculating…' : 'Calculate factor result'}</button>
          {!!inputs.length && sample && <button type="button" onClick={() => {
            setValues(inputs.map(column => sample.values[column.physical] ?? ''));
            setResult(null);
            setError('');
          }}>Use sample inputs</button>}
        </div>
      </fieldset>
    </form>
    <div aria-live="polite">
      <h3>Factor calculation breakdown</h3>
      {error && <p className="notice">{error}</p>}
      {result ? <>
        <dl className="premium-breakdown">
          <div><dt>Value from the rate table</dt><dd>{factorValue.format(result.base)}</dd></div>
          <div><dt>Adjustment you entered</dt><dd>× {result.multiplier}</dd></div>
          <div className="premium-total"><dt>Adjusted result</dt><dd>{
            factorValue.format(result.adjusted_value ?? Number(result.base) * Number(result.multiplier))
          }</dd></div>
        </dl>
        <p className="source">{result.source} · XML line {result.line}</p>
      </> : !error && <p className="muted">The table value, multiplier, and adjusted result will appear here.</p>}
    </div>
  </div>;
}

export default function PremiumCalculator({request, book, routine}) {
  const tables = [...new Map(routine.tables.filter(table => table.id).map(table => [table.id, table])).values()];
  const [query, setQuery] = useState('');
  const [tableId, setTableId] = useState(() => tables.length === 1 ? String(tables[0].id) : '');
  const [detail, detailError] = useLoad(request, tableId ? '/rating/tables/' + tableId : null);
  const matches = tables.filter(table => table.name.toLowerCase().includes(query.trim().toLowerCase()));
  return <section className="panel premium-calculator">
    <h2>Estimate a premium</h2>
    <h3>Table factor calculation</h3>
    <p className="muted">Look up one value in a table referenced by {routine.name} and apply a multiplier.
      Full premium calculation requires running the routine in PolicyCenter.</p>
    {tables.length > 0 ? <div className="desk-toolstrip">
      {tables.length > 1 && <label>Find a base rate table<input type="search" maxLength={250} value={query} onChange={event => {
        setQuery(event.target.value);
        setTableId('');
      }}/></label>}
      <label>Base rate table<select value={tableId} onChange={event => setTableId(event.target.value)}>
        {tables.length > 1 && <option value="">{matches.length ? 'Choose a rate table' : 'No matching rate tables'}</option>}
        {matches.map(table => <option key={table.id} value={table.id}>{table.name}</option>)}
      </select></label>
    </div> : <p className="muted">This routine has no rate table references that resolve in the selected edition.</p>}
    {detailError && <p className="notice">{detailError}</p>}
    {tableId && detail?.table && String(detail.table.id) === tableId &&
      <EstimateForm key={tableId} request={request} book={book} detail={detail}/>}
  </section>;
}
