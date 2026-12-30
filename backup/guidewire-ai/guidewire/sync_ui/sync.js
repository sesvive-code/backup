const rows = document.querySelector('#books');
const filter = document.querySelector('#filter');
const status = document.querySelector('#status');
const progress = document.querySelector('#progress');
const syncAll = document.querySelector('#all');
const destination = document.querySelector('#destination');
const focused = new URLSearchParams(location.search).get('book');
const outcomes = new Map();
let books = [];
let busy = false;

async function api(path, options) {
  const response = await fetch('/api/ratebook-sync' + path, options);
  const result = await response.json();
  if (!response.ok) throw Error(result.detail || 'Sync request failed.');
  return result;
}

function visible() {
  const term = filter.value.trim().toLowerCase();
  return books.filter(book => (book.name + ' ' + book.edition + ' ' + book.jurisdiction).toLowerCase().includes(term));
}

function render() {
  const filtered = visible();
  syncAll.disabled = busy || !filtered.length;
  const active = document.activeElement?.dataset.syncId;
  rows.replaceChildren(...filtered.map(book => {
    const row = document.createElement('tr');
    const outcome = outcomes.get(book.id);
    row.dataset.state = outcome?.state || 'ready';
    if (String(book.id) === focused) row.classList.add('focused');
    for (const value of [book.name, book.edition, book.jurisdiction, outcome?.message || 'Ready']) {
      const cell = row.insertCell();
      cell.textContent = value || '—';
    }
    const action = document.createElement('button');
    action.type = 'button';
    action.dataset.syncId = book.id;
    action.textContent = outcome?.state === 'failed' ? 'Retry' : 'Sync';
    action.setAttribute('aria-label', action.textContent + ' ' + book.name);
    action.disabled = busy;
    action.addEventListener('click', () => sync([book]));
    row.insertCell().append(action);
    return row;
  }));
  if (active && !busy) {
    rows.querySelector('[data-sync-id="' + CSS.escape(active) + '"]')?.focus({preventScroll:true});
  }
}

async function sync(selection) {
  if (busy || !selection.length) return;
  busy = true;
  progress.hidden = false;
  progress.max = selection.length;
  progress.value = 0;
  let failed = 0;
  for (const book of selection) outcomes.set(book.id, {state:'queued',message:'Queued'});
  try {
    for (const [index, book] of selection.entries()) {
      status.textContent = 'Syncing ' + (index + 1) + ' of ' + selection.length + ' · ' + book.name;
      outcomes.set(book.id, {state:'sending',message:'Syncing…'});
      render();
      try {
        const receipt = await api('/' + book.id, {
          method:'POST',headers:{'Content-Type':'application/json'},body:'{}'
        });
        const message = {created:'Synced',updated:'Updated',unchanged:'Already up to date'}[receipt.result];
        outcomes.set(book.id, {state:'success',message});
      } catch (error) {
        failed++;
        outcomes.set(book.id, {state:'failed',message:error.message});
      }
      progress.value = index + 1;
      render();
    }
    status.textContent = (selection.length - failed) + ' of ' + selection.length + ' confirmed by the destination' +
      (failed ? ' · ' + failed + ' failed' : '');
  } finally {
    busy = false;
    render();
  }
}

filter.addEventListener('input', render);
syncAll.addEventListener('click', () => sync(visible()));
try {
  const result = await api('');
  books = result.items;
  destination.href = result.destination;
  destination.hidden = false;
  if (focused) books.sort((left,right) => Number(String(right.id) === focused) - Number(String(left.id) === focused));
  status.textContent = books.length ? books.length + ' indexed Rate Books' : 'No Rate Books are indexed.';
  render();
} catch (error) {
  status.textContent = error.message;
}
