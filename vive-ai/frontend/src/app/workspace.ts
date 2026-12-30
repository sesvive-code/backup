import { CommonModule } from '@angular/common';
import { Component, ElementRef, OnDestroy, computed, effect, inject, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink, RouterLinkActive, RouterOutlet, ActivatedRoute } from '@angular/router';
import { toSignal } from '@angular/core/rxjs-interop';
import { MatButtonModule } from '@angular/material/button';
import { MatProgressBarModule } from '@angular/material/progress-bar';
import cytoscape, { Core } from 'cytoscape';
import { Chart, registerables } from 'chart.js';
import { Api, Entry, Job } from './api';
import { descriptions, pages } from './navigation';

Chart.register(...registerables);

@Component({
  selector: 'sesvive-app',
  imports: [CommonModule, FormsModule, RouterLink, RouterLinkActive, RouterOutlet, MatButtonModule],
  template: `
    <div class="shell">
      <aside [class.open]="menu">
        <a class="brand" routerLink="/agent"><span class="brand-icon">S</span><span>Sesvive<small>RATING AI</small></span></a>
        <nav aria-label="Workspace navigation">
          @for (group of groups; track group.name) {
            <div class="nav-label">{{group.name}}</div>
            @for (link of group.links; track link.key) {
              <a [routerLink]="['/',link.key]" routerLinkActive="active" (click)="menu=false">
                <span class="nav-icon" aria-hidden="true">{{link.icon}}</span>{{link.title}}</a>
            }
          }
        </nav>
        <div class="sidebar-footer"><span class="signal"></span> Local workspace</div>
      </aside>
      <div class="app-main">
        <header>
          <div class="top-left"><button class="menu" mat-button (click)="menu=!menu" aria-label="Toggle navigation">☰</button>
          <span>Workspace</span><span class="breadcrumb">/</span><strong>Sesvive Rating AI</strong></div>
          <button class="secondary" mat-button (click)="access=!access">{{api.connected() ? 'Access settings' : 'Connect API'}}</button>
        </header>
        @if (access) {
          <form class="access" (ngSubmit)="api.connect(token); token=''; access=false">
            <label for="token">Workspace access token</label>
            <div class="actions"><input id="token" type="password" name="token" [(ngModel)]="token" autocomplete="off" required>
            <button class="primary" mat-button type="submit">Connect</button>
            @if (api.connected()) {<button class="secondary" mat-button type="button" (click)="api.connect(''); access=false">Disconnect</button>}</div>
          </form>
        }
        <router-outlet />
      </div>
    </div>
  `,
})
export class App {
  readonly api = inject(Api);
  readonly groups = [{ name: 'Workspace', links: [
    { key: 'agent', title: 'AI Workspace', icon: '✦' },
    { key: 'ratebooks', title: 'Ratebooks', icon: '▤' },
    { key: 'comparison', title: 'Compare & Impact', icon: '◧' },
    { key: 'migration', title: 'Validate & Sync', icon: '◇' },
    { key: 'knowledge', title: 'Knowledge & Settings', icon: '⚙' },
  ] }];
  access = false;
  menu = false;
  token = '';
}

type Index = { name: string; state: string; detail?: string };
type Dashboard = { counts: Partial<Record<string, number>>; indexes: Index[]; jobs: Job[] };
type GraphData = { nodes: Entry[]; edges: { source: number; target: number; relation: string }[]; unresolved: unknown[]; truncated: boolean };
type Source = { scope: string; path: string; available: boolean; files: number; duplicates: number; failed: number };

@Component({
  imports: [CommonModule, FormsModule, RouterLink, MatButtonModule, MatProgressBarModule],
  templateUrl: './workspace.html',
})
export class Workspace implements OnDestroy {
  readonly api = inject(Api);
  private readonly route = inject(ActivatedRoute);
  private readonly params = toSignal(this.route.paramMap);
  readonly panel = signal<string | null>(null);
  readonly key = computed<string>(() => this.panel() ?? this.route.snapshot.data['page'] ?? this.params()?.get('page') ?? 'dashboard');
  readonly knowledge = this.route.snapshot.data['page'] === 'ingestion';
  readonly comparing = this.route.snapshot.data['page'] === 'comparison';
  readonly settingsPanels = [
    { key: 'ingestion', title: 'Data Sources' }, { key: 'indexing', title: 'Indexing' },
    { key: 'models', title: 'AI Models' }, { key: 'settings', title: 'System Health' },
    { key: 'advanced', title: 'Advanced Settings' },
  ];
  readonly page = computed(() => pages.find(p => p.key === this.key()) ?? pages[0]);
  readonly descriptions = descriptions;
  readonly graphHost = viewChild<ElementRef<HTMLDivElement>>('graphHost');
  readonly chartHost = viewChild<ElementRef<HTMLCanvasElement>>('chartHost');
  readonly dashboard = signal<Dashboard | null>(null);
  readonly graphData = signal<GraphData | null>(null);
  readonly output = signal<unknown>(null);
  readonly catalog = signal<Entry[]>([]);
  readonly jobs = signal<Job[]>([]);
  readonly selected = signal<Entry | null>(null);
  readonly activeJob = signal<Job | null>(null);
  readonly error = signal('');
  readonly busy = signal(false);
  readonly indexes = signal<Index[]>([]);
  readonly sources = signal<Source[]>([]);
  readonly lookupColumns = signal<string[]>([]);
  readonly rowOffset = signal<number | null>(null);
  readonly rowFields = computed(() => {
    const fields = new Set<string>();
    if (this.rowOffset() === null) return [];
    for (const entry of this.records(this.output())) {
      for (const [key, value] of Object.entries(entry.data ?? {})) {
        if (value !== null && value !== '' && key !== 'RateTable' && key !== 'Subtype') fields.add(key);
      }
    }
    return [...fields];
  });
  readonly metrics = [
    { key: 'ratebook', name: 'Ratebooks', icon: '▤', link: 'ratebooks' },
    { key: 'table', name: 'Rate tables', icon: '▦', link: 'tables' },
    { key: 'routine', name: 'Rate routines', icon: '≋', link: 'routines' },
    { key: 'symbol', name: 'Code symbols', icon: '‹›', link: 'code' },
  ];
  query = '';
  question = '';
  expected = '';
  scope = 'ratebooks';
  include = '*';
  offset = 0;
  secondaryId: number | null = null;
  readonly preview = signal<{ id: number; offset: number; items: { position: number; artifact: Entry }[] } | null>(null);
  lookupValues: Record<string, string> = {};
  catalogKind = '';
  scenarioDraft = '';
  private requestGeneration = 0;
  private viewGeneration = 0;
  private stream?: AbortController;
  private graph?: Core;
  private chart?: Chart;

  constructor() {
    effect(() => {
      this.key();
      const connected = this.api.connected();
      this.resetPage();
      if (connected) void this.load();
    });
    effect(() => {
      const host = this.graphHost()?.nativeElement;
      const data = this.graphData();
      this.graph?.destroy();
      if (host && data?.nodes.length) {
        this.graph = cytoscape({
          container: host,
          elements: [...data.nodes.map(x => ({ data: { id: String(x.id), label: x.code ?? x.name } })),
                     ...data.edges.map((x, i) => ({ data: { id: 'edge-' + i, source: String(x.source), target: String(x.target) } }))],
          style: [
            { selector: 'node', style: { 'background-color': '#1b8470', label: 'data(label)', 'font-size': 10, 'text-valign': 'bottom', 'text-margin-y': 6, color: '#183747' } },
            { selector: 'edge', style: { width: 2, 'line-color': '#91aab3', 'target-arrow-color': '#91aab3', 'target-arrow-shape': 'triangle', 'curve-style': 'bezier' } },
          ],
          layout: { name: 'breadthfirst', directed: true, padding: 25 },
        });
        this.graph.on('tap', 'node', event => {
          const node = data.nodes.find(item => String(item.id) === event.target.id());
          if (node) this.output.set(node);
        });
      }
    });
    effect(() => {
      const host = this.chartHost()?.nativeElement;
      const data = this.dashboard()?.counts;
      this.chart?.destroy();
      if (host && data && Object.values(data).some(count => (count ?? 0) > 0)) {
        this.chart = new Chart(host, {
          type: 'bar',
          data: { labels: this.metrics.map(m => m.name), datasets: [{
            data: this.metrics.map(m => data[m.key] ?? 0), backgroundColor: '#288977', borderRadius: 5,
          }] },
          options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } },
            scales: { y: { beginAtZero: true, ticks: { precision: 0 } } } },
        });
      }
    });
  }

  private resetPage() {
    this.requestGeneration++;
    this.viewGeneration++;
    this.stream?.abort();
    this.busy.set(false);
    this.error.set('');
    this.output.set(null);
    this.dashboard.set(null);
    this.graphData.set(null);
    this.catalog.set([]);
    this.indexes.set([]);
    this.sources.set([]);
    this.jobs.set([]);
    this.activeJob.set(null);
    this.selected.set(null);
    this.query = '';
    this.question = '';
    this.offset = 0;
    this.secondaryId = null;
    this.preview.set(null);
    this.lookupValues = {};
    this.lookupColumns.set([]);
    this.rowOffset.set(null);
    this.catalogKind = '';
    this.scenarioDraft = '';
  }

  async run<T>(work: () => Promise<T>, consume: (data: T) => void) {
    const generation = ++this.requestGeneration;
    this.error.set('');
    this.busy.set(true);
    try {
      const result = await work();
      if (generation === this.requestGeneration) consume(result);
    } catch (error: unknown) {
      if (generation === this.requestGeneration) {
        const failure = error as { error?: { detail?: unknown }; message?: string };
        const detail = failure.error?.detail;
        this.error.set(typeof detail === 'string' ? detail : failure.message ?? 'Request failed.');
      }
    } finally {
      if (generation === this.requestGeneration) this.busy.set(false);
    }
  }

  async load() {
    const key = this.key();
    if (key === 'dashboard') return this.run(() => this.api.get<Dashboard>('/system/status'), response => this.dashboard.set(response));
    if (key === 'settings' || key === 'advanced') return this.show('/system/diagnostics');
    if (key === 'models') return this.show('/system/models');
    if (key === 'history') return this.run(() => this.api.get<Job[]>('/agent/executions'), response => this.jobs.set(response));
    if (key === 'evaluation') return this.run(() => this.api.get<Entry[]>('/evaluation/results'), response => this.catalog.set(response));
    if (key === 'hierarchy') return this.run(() => this.api.get<Entry[]>('/raptor/trees'), response => this.catalog.set(response));
    if (key === 'ingestion' || key === 'indexing') {
      return this.run(() => Promise.all([
        this.api.get<Index[]>('/index/status'),
        this.api.get<Source[]>('/ingestion/sources'),
        this.api.get<Job[]>('/ingestion/jobs'),
      ]), ([indexes, sources, jobs]) => { this.indexes.set(indexes); this.sources.set(sources); this.jobs.set(jobs); });
    }
    if (key !== 'agent') return this.loadCatalog();
  }

  loadCatalog(offset = 0) {
    this.offset = Math.max(0, offset);
    const params = new URLSearchParams({ q: this.query, offset: String(this.offset), limit: '25' });
    const kind = this.catalogKind || this.page().kind;
    if (kind) params.set('kind', kind);
    return this.run(() => this.api.get<Entry[]>('/catalog?' + params), result => this.catalog.set(result));
  }

  show(path: string) {
    this.rowOffset.set(null);
    return this.run(() => this.api.get(path), data => this.output.set(data));
  }

  post(path: string, input: unknown) {
    return this.run(() => this.api.post(path, input), data => {
      this.output.set(data);
      if (path === '/tests/generate') this.scenarioDraft = JSON.stringify(data, null, 2);
    });
  }

  choose(entry: Entry) {
    this.selected.set(entry);
    this.graphData.set(null);
    this.scenarioDraft = '';
    this.lookupValues = {};
    this.lookupColumns.set([]);
    this.rowOffset.set(null);
    const key = this.key();
    if (key === 'evaluation') { this.output.set(entry.result); return; }
    if (key === 'graph') return this.trace(false);
    if (key === 'impact') return this.trace(true);
    if (key === 'hierarchy') return this.show('/raptor/nodes/' + entry.id);
    if (key === 'flow') return this.post('/rating-flow/analyze', { id: entry.id });
    if (key === 'tables') {
      return this.run(() => this.api.get<{ definition?: { data: { conditions: { columns: { ColumnName: string }[] }[] } } }>('/rate-tables/' + entry.id),
        result => {
          this.lookupColumns.set(result.definition?.data.conditions.flatMap(rule => rule.columns.map(column => column.ColumnName)) ?? []);
          this.output.set(result);
        });
    }
    return this.show('/entities/' + entry.id);
  }

  trace(reverse: boolean) {
    const id = this.selected()?.id;
    if (!id) return;
    const url = reverse ? '/graph/reverse-dependencies' : '/graph/dependencies';
    return this.run(() => this.api.get<GraphData>(url + '?id_=' + id), data => {
      this.graphData.set(data);
      this.output.set(data);
    });
  }

  exact() {
    this.rowOffset.set(null);
    const values = Object.fromEntries(this.lookupColumns().map(column => [column, this.lookupValues[column] ?? '']));
    this.post('/rate-tables/' + this.selected()?.id + '/lookup', { values });
  }

  factorRows(offset = 0) {
    const id = this.selected()?.id;
    if (!id) return;
    return this.run(() => this.api.get<Entry[]>('/rate-tables/' + id + '/rows?limit=25&offset=' + offset),
      data => { this.rowOffset.set(offset); this.output.set(data); });
  }

  benchmark() {
    const ids = this.expected.split(',').map(value => Number(value.trim())).filter(value => Number.isInteger(value) && value > 0);
    if (!this.question.trim() || !ids.length) {
      this.error.set('Supply a search query and expected source IDs.');
      return;
    }
    return this.post('/evaluation/run', { query: { query: this.question }, expected_source_ids: ids });
  }

  begin(path: string, input: unknown, agent = false) {
    return this.run(() => this.api.post<Job>(path, input), job => void this.follow(job, agent));
  }

  async follow(job: Job, agent: boolean) {
    this.stream?.abort();
    const view = this.viewGeneration;
    const ctrl = new AbortController();
    this.stream = ctrl;
    this.activeJob.set(job);
    const path = (agent ? '/agent/executions/' : '/ingestion/jobs/') + job.id;
    try {
      if (['queued', 'running'].includes(job.status)) {
        await this.api.watch(path + '/events', ctrl.signal, event => this.activeJob.set({ ...job, ...event }));
      }
      if (view !== this.viewGeneration || ctrl.signal.aborted) return;
      const detail = await this.api.get<Job>(path);
      if (view !== this.viewGeneration || ctrl.signal.aborted) return;
      this.activeJob.set(detail);
      this.output.set(detail.result ?? detail);
      if (!agent && ['ingestion', 'indexing'].includes(this.key())) await this.load();
    } catch (error) {
      if (!ctrl.signal.aborted && view === this.viewGeneration) this.error.set((error as Error).message);
    }
  }

  migrationAction(action: string) {
    const item = this.output() as { id?: number; fingerprint?: string } | null;
    if (!item?.id || !item.fingerprint) {
      this.error.set('Open a migration plan before continuing.');
      return;
    }
    return this.post('/migration/' + action, { id: item.id, fingerprint: item.fingerprint });
  }

  openMigrationPreview(id: number, offset = 0) {
    return this.run(() => this.api.get<{ position: number; artifact: Entry }[]>(
      '/migration/jobs/' + id + '/changes?limit=25&offset=' + offset
    ), items => this.preview.set({ id, offset, items }));
  }

  exportScenarios() {
    try {
      const payload = JSON.stringify(JSON.parse(this.scenarioDraft), null, 2);
      const url = URL.createObjectURL(new Blob([payload], { type: 'application/json' }));
      const link = document.createElement('a');
      link.href = url;
      link.download = 'sesvive-test-scenarios.json';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      this.error.set('The scenario editor contains invalid JSON.');
    }
  }

  data(value: unknown): Record<string, unknown> {
    return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
  }

  comparisonRows(value: unknown): Record<string, unknown>[] {
    const result = this.data(value);
    const findings = result['findings'];
    const changes = result['changes'] ?? (Array.isArray(findings) ? this.data(findings[0])['changes'] : undefined);
    return Array.isArray(changes) ? changes : [];
  }

  records(value: unknown): Entry[] {
    return Array.isArray(value) ? value : [];
  }

  ngOnDestroy() {
    this.stream?.abort();
    this.graph?.destroy();
    this.chart?.destroy();
  }
}
