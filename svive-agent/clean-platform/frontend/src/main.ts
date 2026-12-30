import { Component, DestroyRef, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { bootstrapApplication } from '@angular/platform-browser';

type Folder = 'ratebooks' | 'rating_docs' | 'pc_code';
type Source = { id: string; path: string; location: string; body: string };
type Answer = { status: string; answer: string; sources: Source[]; untraceable_values?: string[] };
type Report = { before: string; after: string; added: string[]; removed: string[]; changed: string[]; affected: string[]; findings: { code: string; source: string }[] };
type Plan = { id: string; digest: string; author: string; state: string; reviewer?: string; artifact: { comparison: Report } };
type IndexStatus = { model: string; counts: {folder: Folder; files: number; updated: string}[];
  chunks: {folder: Folder; chunks: number}[]; jobs: {folder: Folder; state: string; completed: number; failed: string[]}[] };

@Component({selector: 'ratebook-platform', imports: [FormsModule], templateUrl: './workspace.html'})
class Workspace {
  readonly tabs = ['Sources', 'Ask', 'Compare & validate', 'Migration review'] as const;
  readonly folders = [
    { id: 'ratebooks', label: 'Ratebooks' },
    { id: 'rating_docs', label: 'Guidewire documentation' },
    { id: 'pc_code', label: 'PolicyCenter Gosu' },
  ] as const;
  readonly tab = signal<typeof this.tabs[number]>('Sources');
  readonly files = signal<string[]>([]);
  readonly status = signal<IndexStatus | null>(null);
  readonly answer = signal<Answer | null>(null);
  readonly report = signal<Report | null>(null);
  readonly plans = signal<Plan[]>([]);
  readonly error = signal('');
  readonly busy = signal(false);
  readonly inspection = signal('');
  folder: Folder = 'ratebooks';
  scope: Folder | '' = '';
  ratebook = '';
  before = '';
  after = '';
  query = '';
  mode = 'STRICT';
  filter = '';
  operator = '';
  reviewer = '';

  constructor() {
    void this.loadSources();
    void this.refreshStatus();
    const timer = setInterval(() => void this.refreshStatus(), 6000);
    inject(DestroyRef).onDestroy(() => clearInterval(timer));
  }

  async api<T>(path: string, body?: object, token?: string): Promise<T> {
    const headers: Record<string, string> = {};
    if (body) headers['Content-Type'] = 'application/json';
    if (token) headers['Authorization'] = 'Bearer ' + token;
    const response = await fetch('/api/' + path, {headers, method: body ? 'POST' : 'GET',
      body: body ? JSON.stringify(body) : undefined});
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(typeof payload.detail === 'string' ? payload.detail : 'API returned HTTP ' + response.status);
    }
    return response.json();
  }

  async perform(operation: () => Promise<void>) {
    if (this.busy()) return;
    this.busy.set(true);
    this.error.set('');
    try { await operation(); } catch (error) { this.error.set(String(error)); }
    finally { this.busy.set(false); }
  }

  async refreshStatus() {
    try { this.status.set(await this.api<IndexStatus>('index/status')); }
    catch { this.status.set(null); }
  }

  async loadSources() {
    const folder = this.folder;
    this.files.set([]);
    try {
      const files = await this.api<string[]>('sources/' + folder);
      if (this.folder === folder) this.files.set(files);
    } catch (error) { if (this.folder === folder) this.error.set(String(error)); }
  }

  selectTab(tab: typeof this.tabs[number]) {
    this.tab.set(tab);
    this.error.set('');
    if (tab === 'Migration review') void this.loadPlans();
  }

  fileCount(folder: Folder) { return this.status()?.counts.find(row => row.folder === folder)?.files ?? 0; }
  chunkCount(folder: Folder) { return this.status()?.chunks.find(row => row.folder === folder)?.chunks ?? 0; }
  job(folder: Folder) { return this.status()?.jobs.find(row => row.folder === folder); }
  get noIndex() { return !this.status()?.chunks.some(row => row.chunks > 0); }
  get visibleFiles() { return this.files().filter(path => path.toLowerCase().includes(this.filter.toLowerCase())).slice(0, 200); }

  inspect(path: string) {
    this.ratebook = path;
    void this.perform(async () => {
      const result = await this.api<{counts: object; findings: object[]; edges: object[]}>(
        'ratebooks/analysis?path=' + encodeURIComponent(path));
      this.inspection.set(JSON.stringify({file: path, counts: result.counts, references: result.edges.length, findings: result.findings}, null, 2));
    });
  }

  index(folder: Folder) {
    void this.perform(async () => { await this.api('index/' + folder, {}, this.operator); await this.refreshStatus(); });
  }

  ask() {
    this.answer.set(null);
    void this.perform(async () => this.answer.set(await this.api<Answer>('answers', {
      question: this.query.trim(), folder: this.scope || null, ratebook: this.ratebook || null, mode: this.mode,
    })));
  }

  compare() {
    this.report.set(null);
    void this.perform(async () => this.report.set(await this.api<Report>('ratebooks/compare',
      {before: this.before, after: this.after})));
  }

  stage() {
    void this.perform(async () => {
      await this.api('plans', {before: this.before, after: this.after}, this.operator);
      this.tab.set('Migration review');
      await this.loadPlans();
    });
  }

  async loadPlans() {
    try { this.plans.set(await this.api<Plan[]>('plans')); }
    catch (error) { this.error.set(String(error)); }
  }

  review(plan: Plan, decision: 'approved' | 'rejected') {
    void this.perform(async () => {
      await this.api('plans/' + plan.id + '/decision', {digest: plan.digest, decision}, this.reviewer);
      await this.loadPlans();
    });
  }

  async export(plan: Plan) {
    await this.perform(async () => {
      const body = await this.api('plans/' + plan.id + '/export');
      const url = URL.createObjectURL(new Blob([JSON.stringify(body, null, 2)], {type: 'application/json'}));
      const link = document.createElement('a');
      link.href = url;
      link.download = 'ratebook-plan-' + plan.id + '.json';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
  }
}

void bootstrapApplication(Workspace);
