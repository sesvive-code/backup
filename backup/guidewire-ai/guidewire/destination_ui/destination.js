const rows = document.querySelector('#books');
const status = document.querySelector('#status');
const actionStatus = document.querySelector('#action-status');
const filter = document.querySelector('#filter');
const jurisdictionFilter = document.querySelector('#jurisdiction-filter');
const statusFilter = document.querySelector('#status-filter');
const breakdown = document.querySelector('#jurisdiction-breakdown');
const breakdownEmpty = document.querySelector('#breakdown-empty');
const refresh = document.querySelector('#refresh');
const unsyncAllButton = document.querySelector('#unsync-all');
const feed = document.querySelector('#feed-state');
const empty = document.querySelector('#empty');
const total = document.querySelector('#total');
const jurisdictions = document.querySelector('#jurisdictions');
const latestBook = document.querySelector('#latest-book');
const latestTime = document.querySelector('#latest-time');
const insightsDialog = document.querySelector('#book-insights');
const insightsTitle = document.querySelector('#insights-title');
const insightsState = document.querySelector('#insights-state');
const insightsContent = document.querySelector('#insights-content');
const date = new Intl.DateTimeFormat(undefined, {
  dateStyle:'medium', timeStyle:'short', timeZone:'UTC'
});
const refreshInterval = 4000;
let books = [];
let snapshot;
let loading = false;
let failures = 0;
let inventoryRevision = 0;
const pendingUnsyncs = new Set();
let bulkUnsyncPending = false;

function syncedTime(value) {
  return value && value.replace(' ', 'T') + 'Z';
}

function timeLabel(value) {
  return value ? date.format(new Date(syncedTime(value))) + ' UTC' : '';
}

function jurisdictionOf(book) {
  return book.jurisdiction.trim().toUpperCase();
}

function statusOf(book) {
  return book.status.trim();
}

function updateOptions(select, values, missingLabel) {
  const selected = select.value;
  const options = [...values].sort((left, right) => left.localeCompare(right));
  select.replaceChildren(select.options[0], ...options.map(value =>
    new Option(value || missingLabel, JSON.stringify(value))));
  select.value = options.some(value => JSON.stringify(value) === selected) ? selected : '';
}

function updateBreakdown(counts) {
  const entries = [...counts].sort(([left, leftCount], [right, rightCount]) =>
    rightCount - leftCount || left.localeCompare(right));
  breakdown.replaceChildren(...entries.map(([jurisdiction, count]) => {
    const item = document.createElement('li');
    const label = document.createElement('span');
    label.textContent = jurisdiction || 'Unspecified';
    const bar = document.createElement('meter');
    bar.max = entries[0][1];
    bar.value = count;
    bar.setAttribute('aria-hidden', 'true');
    const number = document.createElement('strong');
    number.textContent = count.toLocaleString();
    item.append(label, bar, number);
    return item;
  }));
  breakdown.hidden = !entries.length;
  breakdownEmpty.hidden = !!entries.length;
}

function render() {
  unsyncAllButton.disabled = bulkUnsyncPending || pendingUnsyncs.size > 0 || books.length === 0;
  const term = filter.value.trim().toLowerCase();
  const jurisdiction = jurisdictionFilter.value ? JSON.parse(jurisdictionFilter.value) : null;
  const selectedStatus = statusFilter.value ? JSON.parse(statusFilter.value) : null;
  const visible = books.filter(book =>
    (jurisdiction === null || jurisdictionOf(book) === jurisdiction) &&
    (selectedStatus === null || statusOf(book) === selectedStatus) &&
    [book.name, book.edition, book.jurisdiction, book.product, book.status]
      .some(value => value.toLowerCase().includes(term)));
  const focused = document.activeElement?.dataset.bookId;
  const focusedTag = document.activeElement?.localName;
  const focusedAction = document.activeElement?.dataset.action;
  rows.replaceChildren(...visible.map(book => {
    const row = document.createElement('tr');
    for (const value of [book.name, book.edition, book.product, jurisdictionOf(book), statusOf(book)]) {
      row.insertCell().textContent = value || '—';
    }
    const time = document.createElement('time');
    time.dateTime = syncedTime(book.synced_at);
    time.textContent = timeLabel(book.synced_at);
    row.insertCell().append(time);
    const link = document.createElement('a');
    link.href = '/api/ratebooks/' + encodeURIComponent(book.id) + '/xml';
    link.dataset.bookId = book.id;
    link.dataset.action = 'download';
    link.textContent = 'Download XML';
    link.setAttribute('aria-label', 'Download XML for ' + book.name);
    const unsyncButton = document.createElement('button');
    unsyncButton.type = 'button';
    unsyncButton.textContent = pendingUnsyncs.has(book.id) ? 'Unsyncing…' : 'Unsync';
    unsyncButton.disabled = bulkUnsyncPending || pendingUnsyncs.has(book.id);
    unsyncButton.dataset.bookId = book.id;
    unsyncButton.setAttribute('aria-label', 'Unsync ' + book.name + ' edition ' + book.edition);
    unsyncButton.addEventListener('click', () => unsync(book, unsyncButton));
    const actions = document.createElement('div');
    actions.className = 'row-actions';
    const insightsLink = document.createElement('a');
    insightsLink.href = '/api/ratebooks/' + encodeURIComponent(book.id) + '/insights';
    insightsLink.textContent = 'Insights';
    insightsLink.dataset.bookId = book.id;
    insightsLink.dataset.action = 'insights';
    insightsLink.setAttribute('aria-label', 'Insights for ' + book.name + ' edition ' + book.edition);
    insightsLink.addEventListener('click', event => {
      event.preventDefault();
      showInsights(insightsLink.href);
    });
    actions.append(insightsLink, link, unsyncButton);
    row.insertCell().append(actions);
    return row;
  }));
  if (focused) {
    const action = focusedAction ? '[data-action="' + CSS.escape(focusedAction) + '"]' : '';
    const replacement = rows.querySelector(focusedTag + '[data-book-id="' + CSS.escape(focused) + '"]' + action + ':not(:disabled)');
    (replacement || filter).focus({preventScroll:true});
  }
  empty.hidden = !!visible.length || snapshot === undefined;
  empty.textContent = books.length ? 'No received Rate Books match this filter.' : 'Synced Rate Books will appear here.';
  const summary = visible.length === books.length
    ? books.length.toLocaleString() + ' received'
    : visible.length.toLocaleString() + ' of ' + books.length.toLocaleString() + ' received';
  if (snapshot !== undefined && status.textContent !== summary) status.textContent = summary;
}

function updateInventory(items) {
  books = items.sort((left,right) =>
    right.synced_at.localeCompare(left.synced_at) || left.name.localeCompare(right.name));
  total.textContent = books.length.toLocaleString();
  const counts = new Map();
  for (const book of books) {
    const jurisdiction = jurisdictionOf(book);
    counts.set(jurisdiction, (counts.get(jurisdiction) ?? 0) + 1);
  }
  jurisdictions.textContent = (counts.size - Number(counts.has(''))).toLocaleString();
  updateOptions(jurisdictionFilter, counts.keys(), 'Unspecified');
  updateOptions(statusFilter, new Set(books.map(statusOf)), 'Unspecified');
  updateBreakdown(counts);
  latestBook.textContent = books[0]?.name || '—';
  latestTime.dateTime = syncedTime(books[0]?.synced_at) || '';
  latestTime.textContent = timeLabel(books[0]?.synced_at);
  render();
}

function showConnection(state, text) {
  if (feed.dataset.state === state) return;
  feed.dataset.state = state;
  feed.textContent = text;
}

async function unsync(book, button) {
  const label = [book.name, book.edition, book.jurisdiction].filter(Boolean).join(' · ');
  if (!window.confirm('Unsync ' + label + '? This removes the copy from this destination.')) return;

  pendingUnsyncs.add(book.id);
  unsyncAllButton.disabled = true;
  button.disabled = true;
  button.textContent = 'Unsyncing…';
  actionStatus.textContent = 'Unsyncing ' + label + '…';
  try {
    const response = await fetch('/api/ratebooks/' + encodeURIComponent(book.id), {
      method: 'DELETE',
      headers: {'X-Ratebook-Action': 'unsync'},
      signal: AbortSignal.timeout(8000)
    });
    if (!response.ok) throw Error('Could not unsync the Rate Book.');
    inventoryRevision++;
    snapshot = null;
    updateInventory(books.filter(item => item.id !== book.id));
    actionStatus.textContent = 'Unsynced ' + label + '.';
  } catch {
    actionStatus.textContent = 'Could not confirm Unsync for ' + label + '.';
  } finally {
    pendingUnsyncs.delete(book.id);
    render();
    load();
  }
}

async function unsyncAll() {
  if (!window.confirm('Unsync every Rate Book from this destination, including books outside the current filters? Source books are kept.')) return;

  bulkUnsyncPending = true;
  actionStatus.textContent = 'Unsyncing all Rate Books…';
  render();
  try {
    const response = await fetch('/api/ratebooks', {
      method: 'DELETE',
      headers: {'X-Ratebook-Action': 'unsync-all'},
      signal: AbortSignal.timeout(15000)
    });
    if (!response.ok) throw Error('Could not unsync all Rate Books.');
    const {removed} = await response.json();
    inventoryRevision++;
    snapshot = null;
    updateInventory([]);
    actionStatus.textContent = 'Rate Books unsynced: ' + removed.toLocaleString() + '.';
  } catch {
    actionStatus.textContent = 'Could not confirm Unsync all. The inventory will refresh.';
  } finally {
    bulkUnsyncPending = false;
    render();
    load();
  }
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function insightsTable(title, columns, records, emptyMessage) {
  const section = element('section');
  section.append(element('h3', title));
  if (!records.length) {
    section.append(element('p', emptyMessage));
    return section;
  }
  const wrapper = element('div', undefined, 'table-box');
  const table = element('table');
  const heading = table.createTHead().insertRow();
  for (const column of columns) {
    const cell = element('th', column);
    cell.scope = 'col';
    heading.append(cell);
  }
  const body = table.createTBody();
  for (const record of records) {
    const row = body.insertRow();
    for (const value of record) {
      const cell = row.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value;
    }
  }
  wrapper.append(table);
  section.append(wrapper);
  return section;
}

function renderInsights({book, tables, routines, factor_rows, missing_definitions, review}, url, signal) {
  const detail = element('section', undefined, 'insight-panel');
  detail.hidden = true;
  let currentRequest;
  function xmlDisclosure(title, xml) {
    const wrapper = element('details');
    const pre = element('pre');
    pre.append(element('code', xml));
    wrapper.append(element('summary', title), pre);
    return wrapper;
  }
  function drillDown(item, kind) {
    const name = item.name || 'Unnamed';
    const button = element('button', name, 'insight-link');
    button.type = 'button';
    button.addEventListener('click', async () => {
      currentRequest?.abort();
      const request = new AbortController();
      currentRequest = request;
      const combined = AbortSignal.any([signal, request.signal, AbortSignal.timeout(15000)]);
      detail.hidden = false;
      const status = element('p', 'Loading export details…');
      status.setAttribute('role', 'status');
      detail.replaceChildren(element('h3', name), status);
      detail.scrollIntoView({block: 'nearest'});
      try {
        const response = await fetch(url + '/' + kind + '/' + item.index, {cache: 'no-store', signal: combined});
        if (!response.ok) throw Error('Could not load details from the received export.');
        const data = await response.json();
        if (combined.aborted) return;
        status.textContent = 'XML line ' + data.line + (data.parameter_set ? ' · Parameter set ' + data.parameter_set : '');
        if (kind === 'routines') {
          detail.append(insightsTable('Calculation steps', ['Step / operand', 'XML line', 'Exported fields and arguments'],
            data.steps.flatMap(step => [
              [step.fields.StepType || 'Step', step.line, Object.entries(step.fields).map(([key,value])=>key+' = '+value).join(' · ')],
              ...step.operands.map(operand=>[
                operand.fields.OperandType || 'Operand', operand.line,
                [...Object.entries(operand.fields), ...operand.arguments.flatMap(argument=>Object.entries(argument))]
                  .map(([key,value])=>key+' = '+value).join(' · ')
              ])
            ]), 'No calculation steps were exported.'));
        } else {
          detail.append(insightsTable('Columns and match operations', ['Column', 'Role', 'Type', 'Match operation', 'XML line'],
            data.columns.map(column=>[column.name, column.role, column.type || '—', column.match || '—', column.line]),
            'No column definitions in this export.'));
          const headers = data.columns.length
            ? data.columns.map(column=>[column.name || column.physical, column.physical])
            : [...new Set(data.rows.flatMap(row=>Object.keys(row.values)))].map(key=>[key,key]);
          detail.append(insightsTable('Exported rows (first 25)', ['XML line', ...headers.map(([label])=>label)],
            data.rows.map(row=>[row.line, ...headers.map(([,key])=>row.values[key] ?? '—')]),
            'No rows are attached directly to this table.'));
        }
        detail.append(xmlDisclosure('View exported XML', data.xml));
        if (data.definition_xml) detail.append(xmlDisclosure('View table definition XML', data.definition_xml));
      } catch (error) {
        if (!request.signal.aborted && !signal.aborted) status.textContent = error.message || 'Could not load export details.';
      }
    });
    return button;
  }
  const metadata = element('dl', undefined, 'insights-meta');
  for (const [label, value] of [
    ['Edition', book.edition], ['Product', book.product], ['Jurisdiction', book.jurisdiction],
    ['Status', book.status], ['Effective date', book.effective]
  ]) {
    const entry = element('div');
    entry.append(element('dt', label), element('dd', value || '—'));
    metadata.append(entry);
  }
  const metrics = element('div', undefined, 'metrics');
  for (const [label, count] of [
    ['Rate tables', tables.length], ['Rate routines', routines.length],
    ['Direct factor rows', factor_rows], ['Missing definitions', missing_definitions]
  ]) {
    const metric = element('div', undefined, 'metric');
    metric.append(element('span', label), element('strong', count.toLocaleString()));
    metrics.append(metric);
  }
  const coverage = insightsTable('Export coverage', ['Based-on links', 'Tables without direct rows', 'Missing definitions', 'Unresolved routine links'],
    [[review.based_on, review.no_direct_rows, missing_definitions, review.unresolved_references].map(value => value.toLocaleString())]);
  const dependencies = element('section', undefined, 'insight-panel');
  dependencies.append(element('h3', 'Calculation dependency map'));
  if (routines.length) {
    const label = element('label', 'Calculation routine');
    const select = element('select');
    for (const [index, routine] of routines.entries()) {
      const option = element('option', routine.name || 'Unnamed routine');
      option.value = String(index);
      select.append(option);
    }
    const links = element('div', undefined, 'insight-dependencies');
    const byName = new Map(tables.map(table => [table.name.toLowerCase(), table]));
    function showRoutine() {
      const routine = routines[Number(select.value)];
      const list = element('ul');
      for (const name of routine.tables) {
        const row = element('li');
        const table = byName.get(name.toLowerCase());
        if (table && !routine.unresolved_tables.includes(name)) row.append(drillDown(table, 'tables'));
        else row.textContent = name + ' · Unresolved in this export';
        list.append(row);
      }
      const routineButton = drillDown(routine, 'routines');
      routineButton.textContent = 'View calculation steps';
      links.replaceChildren(routineButton,
        routine.tables.length ? list : element('p', 'No table references in this routine.'));
    }
    select.addEventListener('change', showRoutine);
    label.append(select);
    dependencies.append(label, links);
    showRoutine();
  } else dependencies.append(element('p', 'No routine definitions in this export.'));
  const distribution = element('section', undefined, 'insight-panel');
  distribution.append(element('h3', 'Largest tables by exported rows'));
  if (tables.length) {
    for (const table of tables.slice(0,8)) {
      const row = element('div', undefined, 'insight-distribution');
      const meter = element('meter');
      meter.max = Math.max(1, tables[0].rows);
      meter.value = table.rows;
      meter.setAttribute('aria-label', table.name + ' exported rows');
      row.append(drillDown(table, 'tables'), meter, element('strong', table.rows.toLocaleString()));
      distribution.append(row);
    }
  } else distribution.append(element('p', 'No tables in this export.'));
  distribution.append(element('p', 'Counts cover rows attached directly to each table in the received XML.'));
  const grid = element('div', undefined, 'insight-grid');
  grid.append(dependencies, distribution);
  insightsContent.replaceChildren(element('h3', book.name), metadata, metrics, coverage, grid, detail,
    insightsTable('Rate tables', ['Table', 'Direct rows', 'Based on', 'Definition'],
      tables.map(table => [drillDown(table, 'tables'), table.rows.toLocaleString(), table.based_on || '—',
        table.definition_found ? 'In export' : table.missing_definition ? 'Missing from export' : '—']), 'No rate tables in this export.'),
    insightsTable('Rate routines', ['Routine', 'Referenced table codes'],
      routines.map(routine => [drillDown(routine, 'routines'), routine.tables.join(', ') || '—']),
      'No rate routines in this export.'));
}

async function showInsights(url) {
  insightsTitle.textContent = 'Rate Book Intelligence';
  insightsState.textContent = 'Loading rate book insights…';
  insightsContent.replaceChildren();
  const controller = new AbortController();
  insightsDialog.addEventListener('close', () => controller.abort(), {once: true});
  insightsDialog.showModal();
  try {
    const response = await fetch(url, {
      cache: 'no-store',
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)])
    });
    if (!response.ok) {
      const error = await response.json();
      throw Error(typeof error.detail === 'string' ? error.detail : 'Could not load rate book insights.');
    }
    const data = await response.json();
    if (!controller.signal.aborted) {
      renderInsights(data, url, controller.signal);
      insightsState.textContent = '';
    }
  } catch (error) {
    if (!controller.signal.aborted) insightsState.textContent = error.message || 'Could not load rate book insights.';
  }
}

async function load({manual = false} = {}) {
  if (loading) return;
  loading = true;
  const revision = inventoryRevision;
  if (manual) refresh.disabled = true;
  try {
    const response = await fetch('/api/ratebooks', {cache:'no-store', signal:AbortSignal.timeout(8000)});
    if (!response.ok) throw Error('Could not load the destination inventory.');
    const {items} = await response.json();
    if (revision !== inventoryRevision) return;
    const next = JSON.stringify(items);
    if (next !== snapshot) {
      snapshot = next;
      updateInventory(items);
    }
    failures = 0;
    showConnection('live', 'Live · refreshes every 4s');
  } catch {
    showConnection('offline', 'Connection interrupted · retrying');
    if (snapshot === undefined) status.textContent = 'Waiting for the destination inventory.';
    failures++;
  } finally {
    loading = false;
    refresh.disabled = false;
  }
}

async function poll() {
  if (!document.hidden) await load();
  setTimeout(poll, failures ? Math.min(refreshInterval * 2 ** failures, 30000) : refreshInterval);
}

filter.addEventListener('input', render);
jurisdictionFilter.addEventListener('change', render);
statusFilter.addEventListener('change', render);
refresh.addEventListener('click', () => load({manual:true}));
unsyncAllButton.addEventListener('click', unsyncAll);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) load();
});
poll();
