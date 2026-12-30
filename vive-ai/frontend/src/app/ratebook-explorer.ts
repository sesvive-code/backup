import { Component, DestroyRef, computed, effect, inject, signal } from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Api, Entry, Job } from './api';

type Section = 'Overview' | 'Editions' | 'Rate Tables' | 'Rate Routines' | 'Parameters' | 'Dependencies';
type Fields = Record<string, unknown>;
type Artifact = Entry & {
  ordinal?: number;
};
type Explanation = { pending?: boolean; answer?: string; citations?: Fields[]; error?: string };

@Component({
  imports: [FormsModule, NgTemplateOutlet],
  templateUrl: './ratebook-explorer.html',
  styleUrl: './ratebook-explorer.scss',
})
export class RatebookExplorer {
  readonly api = inject(Api);
  readonly sections: Section[] = ['Overview', 'Rate Tables', 'Rate Routines', 'Parameters', 'Dependencies', 'Editions'];
  readonly books = signal<Artifact[]>([]);
  readonly book = signal<Artifact | null>(null);
  readonly section = signal<Section>('Overview');
  readonly entries = signal<Artifact[]>([]);
  readonly selected = signal<Artifact | null>(null);
  readonly children = signal<Artifact[]>([]);
  readonly factorColumns = computed(() => [...new Set(this.children().flatMap(row =>
    this.fields(row.data).map(([key]) => key).filter(key => key !== 'RateTable' && key !== 'Subtype')
  ))]);
  readonly explanations = signal<Record<number, Explanation>>({});
  readonly error = signal('');
  readonly busy = signal(false);
  readonly size = 25;
  query = '';
  bookOffset = 0;
  sectionOffset = 0;
  childOffset = 0;
  private revision = 0;
  private explanationRequests = new AbortController();

  constructor() {
    inject(DestroyRef).onDestroy(() => this.explanationRequests.abort());
    effect(() => {
      const connected = this.api.connected();
      this.revision++;
      this.busy.set(false);
      this.error.set('');
      this.books.set([]);
      this.book.set(null);
      this.resetDetails();
      if (connected) void this.findBooks();
    });
  }

  private resetDetails() {
    this.selected.set(null);
    this.children.set([]);
    this.explanationRequests.abort();
    this.explanationRequests = new AbortController();
    this.explanations.set({});
    this.childOffset = 0;
  }

  private async run(work: (current: () => boolean) => Promise<void>) {
    const generation = ++this.revision;
    const current = () => generation === this.revision;
    this.error.set('');
    this.busy.set(true);
    try {
      await work(current);
    } catch (error) {
      if (current()) {
        const detail = (error as { error?: { detail?: unknown } }).error?.detail;
        this.error.set(typeof detail === 'string' ? detail : 'The ratebook request failed. Check the API connection and try again.');
      }
    } finally {
      if (current()) this.busy.set(false);
    }
  }

  findBooks(offset = 0) {
    this.bookOffset = offset;
    return this.run(async current => {
      const params = new URLSearchParams({ kind: 'ratebook', q: this.query.trim(), limit: String(this.size), offset: String(offset) });
      const books = await this.api.get<Artifact[]>('/catalog?' + params);
      if (current()) this.books.set(books);
    });
  }

  openBook(book: Artifact) {
    this.book.set(book);
    return this.openSection('Overview');
  }

  openSection(section: Section, offset = 0) {
    const book = this.book();
    if (!book) return;
    this.section.set(section);
    this.sectionOffset = offset;
    this.entries.set([]);
    this.resetDetails();
    return this.run(async current => {
      const path = '/ratebooks/' + book.id;
      if (section === 'Overview') {
        const detail = await this.api.get<Artifact>(path);
        if (current()) this.book.set(detail);
      } else {
        if (section === 'Dependencies') {
          const graph = await this.api.get<{ nodes: Artifact[] }>('/graph/dependencies?id_=' + book.id);
          if (current()) this.entries.set(graph.nodes.filter(node => node.id !== book.id));
          return;
        }
        const endpoint = section.replace(/^Rate /, '').toLowerCase();
        const items = await this.api.get<Artifact[]>(path + '/' + endpoint + this.page(offset));
        if (current()) this.entries.set(items);
      }
    });
  }

  openArtifact(item: Artifact) {
    this.resetDetails();
    this.selected.set(item);
    return this.run(async current => {
      const path = this.childPath(item);
      if (path) {
        const entries = await this.api.get<Artifact[]>(path + this.page(0));
        if (current()) this.children.set(entries);
      } else {
        const detail = await this.api.get<Artifact & { parameters?: Artifact[] }>('/entities/' + item.id);
        if (current()) {
          this.selected.set(detail);
          this.children.set(detail.parameters ?? []);
        }
      }
    });
  }

  changeChildPage(offset: number) {
    const item = this.selected();
    const path = item && this.childPath(item);
    if (!path) return;
    return this.run(async current => {
      const entries = await this.api.get<Artifact[]>(path + this.page(offset));
      if (current()) {
        this.childOffset = offset;
        this.children.set(entries);
      }
    });
  }

  private childPath(item: Artifact) {
    if (this.section() === 'Rate Routines') return '/rate-routines/' + item.id + '/steps';
    if (this.section() === 'Rate Tables') return '/rate-tables/' + item.id + '/rows';
    return null;
  }

  private page(offset: number) {
    return '?limit=' + this.size + '&offset=' + offset;
  }

  async explain(step: Artifact, routineStep = true) {
    const abort = this.explanationRequests.signal;
    const update = (result: Explanation) => {
      if (!abort.aborted) this.explanations.update(items => ({ ...items, [step.id]: result }));
    };
    update({ pending: true });
    try {
      const job = await this.api.post<Job>('/agent/execute', {
        query: routineStep ? 'Explain this rating routine step in plain language. Describe what it does, its inputs, and its output when shown by the evidence.'
          : 'Explain the selected rating artifact in plain language, including its purpose and any important information the sources leave out.',
        ...(routineStep ? { routine_step_id: step.id } : { explain_entity_id: step.id }),
      });
      if (abort.aborted) return;
      const path = '/agent/executions/' + job.id;
      if (['queued', 'running'].includes(job.status)) {
        await this.api.watch(path + '/events', abort, () => {});
      }
      if (abort.aborted) return;
      const detail = await this.api.get<Job>(path);
      const answer = detail.result?.['answer'];
      if (typeof answer !== 'string') {
        update({ error: 'The explanation could not be completed. Try again.' });
        return;
      }
      const missing = detail.result?.['missing_information'];
      if (Array.isArray(missing) && missing.includes('Configured Ollama chat model')) {
        update({ error: 'Select an Ollama chat model to generate explanations.' });
        return;
      }
      update({ answer, citations: this.list(detail.result?.['source_citations']) });
    } catch {
      update({ error: 'The explanation could not be loaded. Check the API connection and try again.' });
    }
  }

  field(item: Artifact, key: string) {
    return this.display(item.data?.[key]);
  }

  display(value: unknown): string {
    return value == null || value === '' ? '—' : String(value);
  }

  label(key: string) {
    return key.replace(/([a-z0-9])([A-Z])/g, '$1 $2').replaceAll('_', ' ');
  }

  list(value: unknown): Fields[] {
    return Array.isArray(value) ? value.filter(item => this.object(item)) : [];
  }

  object(value: unknown): value is Fields {
    return !!value && typeof value === 'object' && !Array.isArray(value);
  }

  array(value: unknown): unknown[] | null {
    return Array.isArray(value) ? value : null;
  }

  fields(value: unknown) {
    return this.object(value) ? Object.entries(value).filter(([, data]) => data !== null && data !== '') : [];
  }
}
