import { Component, DestroyRef, OnInit, computed, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { bootstrapApplication } from '@angular/platform-browser';

interface Source {
  file: string;
  path: string;
  location: string;
  content?: string;
  rows?: { row: number; cells: unknown[] }[];
}
interface IndexedFile { path: string; chunks: number; }
interface Chat { id: string; title: string; }
type AnswerStatus = 'GROUNDED' | 'PARTIAL' | 'NOT_FOUND' | 'UNVERIFIED' | 'NO_INDEX' | 'GENERAL_KNOWLEDGE';
type IndexFolder = 'ratebooks' | 'rating_docs';
const STATUS_LABELS: Record<AnswerStatus, string> = {
  GROUNDED: 'Grounded', PARTIAL: 'Partial', NOT_FOUND: 'Not found',
  UNVERIFIED: 'Unverified', NO_INDEX: 'No index', GENERAL_KNOWLEDGE: 'General knowledge',
};
interface IndexStatus {
  total_chunks: number;
  total_files: number;
  per_folder_counts: Record<string, { chunks: number; files: number }>;
  last_indexed_at: string | null;
  indexing_in_progress: boolean;
  healthy: boolean;
  last_run_failed: boolean;
  failed_files: string[];
  workers: Record<IndexFolder, boolean>;
}
interface Turn {
  id: string;
  question: string;
  model: string;
  saved: boolean;
  vote?: -1 | 1;
  result: {
    answer: string; sources: Source[]; tool_calls: unknown[]; failed?: boolean; status?: AnswerStatus;
    searched?: string[]; warnings?: string[]; untraceable_values?: string[];
  };
}
interface Health {
  postgres: boolean;
  ollama: boolean;
  mcp: boolean;
  history: boolean;
  models: string[];
  default_model: string;
  top_k: number;
  max_rounds: number;
  round_limit: number;
}

async function request(path: string, body?: object): Promise<Response> {
  const response = await fetch('/api' + path, body === undefined ? undefined : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === 'string' ? error.detail :
      'The API request failed (' + response.status + '). Check that the backend is running.');
  }
  return response;
}

async function read<T>(path: string): Promise<T> {
  return (await request(path)).json();
}

type JobEvent<T> = { type: 'token' | 'status' | 'line' | 'error'; value: string }
  | { type: 'result'; value: T };

async function runJob<T>(
  path: string, body: object, onEvent: (event: JobEvent<T>) => void,
): Promise<T> {
  const response = await request(path, body);
  if (!response.body) throw new Error('The backend returned an empty stream.');
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = '';
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) throw new Error('The backend closed the stream before the operation finished.');
      const lines = (pending + value).split('\n');
      pending = lines.pop() ?? '';
      for (const line of lines) {
        if (!line) continue;
        const event = JSON.parse(line) as JobEvent<T>;
        if (event.type === 'error') throw new Error(event.value);
        if (event.type === 'result') return event.value;
        onEvent(event);
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

@Component({
  selector: 'source-preview',
  template: `
    @if (source().rows?.length) {
      <div class="table-scroll"><table>
        <thead><tr><th scope="col">Row</th>@for (column of rowColumns(); track column) {
          <th scope="col">{{ column + 1 }}</th>
        }</tr></thead>
        <tbody>@for (row of source().rows; track $index) {
          <tr><th scope="row">{{ row.row }}</th>@for (column of rowColumns(); track column) {
            <td>{{ row.cells[column] ?? '' }}</td>
          }</tr>
        }</tbody>
      </table></div>
    }
    @if (cells(); as table) {
      <div class="table-scroll"><table>
        <thead><tr>@for (column of table.columns; track column) { <th scope="col">{{ column }}</th> }</tr></thead>
        <tbody>@for (row of table.rows; track $index) {
          <tr>@for (column of table.columns; track column) { <td>{{ row.get(column) ?? '' }}</td> }</tr>
        }</tbody>
      </table></div>
    } @else if (source().content) { <pre>{{ source().content }}</pre> }
  `,
})
class SourcePreview {
  readonly source = input.required<Source>();
  readonly rowColumns = computed(() => Array.from({
    length: Math.max(0, ...(this.source().rows ?? []).map(row => row.cells.length)),
  }, (_, i) => i));
  readonly cells = computed(() => {
    const { path, content } = this.source();
    if (!content || !/\.(xlsx|xlsm|csv)$/i.test(path)) return undefined;
    const lines = content.split(/\r?\n/);
    if (/^\[.*\]$/.test(lines[0])) lines.shift();
    const rows = lines.map(line => {
      const row = new Map<string, string>();
      for (const cell of line.split(' | ')) {
        const separator = cell.indexOf(': ');
        if (separator >= 0) row.set(cell.slice(0, separator), cell.slice(separator + 2));
      }
      return row;
    }).filter(row => row.size);
    return rows.length ? { rows, columns: [...new Set(rows.flatMap(row => [...row.keys()]))] } : undefined;
  });
}

@Component({
  selector: 'rating-workspace',
  imports: [FormsModule, SourcePreview],
  templateUrl: './workspace.html',
})
class Workspace implements OnInit {
  readonly statusLabels = STATUS_LABELS;
  readonly index = signal<IndexStatus | null>(null);
  readonly indexError = signal('');
  readonly mode = signal<'STRICT' | 'GENERAL'>('STRICT');
  readonly view = signal<'documents' | 'chat'>('documents');
  readonly health = signal<Health | null>(null);
  readonly connectionError = signal('');
  readonly files = signal<IndexedFile[]>([]);
  readonly file = signal<IndexedFile | undefined>(undefined);
  readonly chunks = signal<Source[]>([]);
  readonly page = signal(1);
  readonly hasNext = signal(false);
  readonly documentError = signal('');
  readonly loadingFiles = signal(false);
  readonly loadingChunks = signal(false);
  readonly chats = signal<Chat[]>([]);
  readonly turns = signal<Turn[]>([]);
  readonly chatId = signal<string>(crypto.randomUUID());
  readonly chatError = signal('');
  readonly historyError = signal('');
  readonly sending = signal(false);
  readonly openingChat = signal(false);
  readonly activeQuestion = signal('');
  readonly status = signal('');
  readonly indexFolders = [
    { key: 'ratebooks', label: 'Ratebooks' },
    { key: 'rating_docs', label: 'Rating documents' },
  ] as const;
  readonly indexJobs = signal<Partial<Record<IndexFolder, { running: boolean; lines: string[]; status: string }>>>({});
  folder = 'ratebooks';
  filter = signal('');
  model = '';
  topK = 5;
  maxRounds = 6;
  showTrace = true;
  question = '';
  private fileRequest = 0;
  private chunkRequest = 0;
  private readonly sessionTurns = new Map<string, Turn[]>();
  private readonly destroyRef = inject(DestroyRef);
  private checkingIndex = false;

  ngOnInit() {
    void this.refresh();
    void this.loadFiles();
    void this.refreshIndex();
    const poll = window.setInterval(() => void this.refreshIndex(), 5000);
    this.destroyRef.onDestroy(() => window.clearInterval(poll));
  }

  async refreshIndex() {
    if (this.checkingIndex) return;
    this.checkingIndex = true;
    try {
      const previous = this.index();
      const current = await read<IndexStatus>('/index/status');
      this.index.set(current);
      this.indexError.set('');
      if (previous && (previous.last_indexed_at !== current.last_indexed_at ||
          previous.total_chunks !== current.total_chunks || previous.total_files !== current.total_files)) {
        void this.loadFiles();
      }
    } catch (error) {
      this.indexError.set('Index status unavailable. Check the backend connection.');
    } finally {
      this.checkingIndex = false;
    }
  }

  statusOf(turn: Turn): AnswerStatus {
    const status = turn.result.status ?? 'UNVERIFIED';
    return status === 'GROUNDED' && !turn.result.sources.length ? 'UNVERIFIED' : status;
  }

  updatedAt(value: string | null) {
    return value ? new Date(value).toLocaleString() : 'Unknown';
  }

  async refresh() {
    this.connectionError.set('');
    try {
      const health = await read<Health>('/health');
      if (!this.health()) {
        this.topK = health.top_k;
        this.maxRounds = health.max_rounds;
      }
      this.health.set(health);
      if (!health.models.includes(this.model)) {
        this.model = health.models.includes(health.default_model) ? health.default_model : health.models[0] ?? '';
      }
      await this.loadChats();
    } catch (error) {
      this.connectionError.set(String(error));
    }
  }

  async loadFiles() {
    const id = ++this.fileRequest;
    ++this.chunkRequest;
    const selectedPath = this.file()?.path;
    this.file.set(undefined);
    this.files.set([]);
    this.chunks.set([]);
    this.loadingChunks.set(false);
    this.loadingFiles.set(true);
    this.documentError.set('');
    try {
      const query = this.folder ? '?folder=' + encodeURIComponent(this.folder) : '';
      const files = await read<IndexedFile[]>('/documents' + query);
      if (id !== this.fileRequest) return;
      this.files.set(files);
      const selected = files.find(file => file.path === selectedPath) ?? files[0];
      if (selected) void this.selectFile(selected);
    } catch (error) {
      if (id === this.fileRequest) this.documentError.set(String(error));
    } finally {
      if (id === this.fileRequest) this.loadingFiles.set(false);
    }
  }

  get visibleFiles() {
    const query = this.filter().trim().toLowerCase();
    return this.files().filter(file => file.path.toLowerCase().includes(query));
  }

  async selectFile(file: IndexedFile, page = 1) {
    const id = ++this.chunkRequest;
    this.file.set(file);
    this.page.set(page);
    this.chunks.set([]);
    this.hasNext.set(false);
    this.documentError.set('');
    this.loadingChunks.set(Boolean(file.chunks));
    if (!file.chunks) return;
    try {
      const query = new URLSearchParams({ path: file.path, page: String(page) });
      const result = await read<{ chunks: Source[]; has_next: boolean }>('/documents/chunks?' + query);
      if (id !== this.chunkRequest) return;
      this.chunks.set(result.chunks);
      this.hasNext.set(result.has_next);
    } catch (error) {
      if (id === this.chunkRequest) this.documentError.set(String(error));
    } finally {
      if (id === this.chunkRequest) this.loadingChunks.set(false);
    }
  }

  private async loadChats() {
    let saved: Chat[] = [];
    this.historyError.set('');
    try {
      if (this.health()?.history) saved = await read<Chat[]>('/chats');
      else this.historyError.set('Chat storage is unavailable.');
    } catch (error) {
      this.historyError.set(String(error));
    }
    const local = Array.from(this.sessionTurns, ([id, turns]) => ({ id, title: turns[0]?.question.slice(0, 100) }))
      .filter(chat => chat.title && !saved.some(item => item.id === chat.id)).reverse();
    this.chats.set([...local, ...saved]);
  }

  newChat() {
    this.chatId.set(crypto.randomUUID());
    this.turns.set([]);
    this.question = '';
    this.chatError.set('');
    this.view.set('chat');
  }

  async openChat(id: string) {
    this.openingChat.set(true);
    this.chatError.set('');
    this.view.set('chat');
    try {
      const turns = this.sessionTurns.get(id) ?? await read<Turn[]>('/chats/' + id);
      this.chatId.set(id);
      this.turns.set(turns);
      this.question = '';
    } catch (error) {
      this.chatError.set(String(error));
    } finally {
      this.openingChat.set(false);
    }
  }

  async send() {
    const question = this.question.trim();
    if (!question || !this.model || !this.index()?.total_chunks || this.sending() || this.openingChat()) return;
    const id = this.chatId();
    this.sending.set(true);
    this.activeQuestion.set(question);
    this.status.set('Connecting to the agent…');
    this.chatError.set('');
    this.question = '';
    try {
      const turn = await runJob<Turn>('/chats/' + id + '/turns', {
        question, model: this.model, folder: this.folder || null,
        top_k: this.topK, max_rounds: this.maxRounds, mode: this.mode(),
      }, event => {
        if (event.type === 'status') this.status.set(event.value);
      });
      this.turns.update(turns => [...turns, turn]);
      this.sessionTurns.set(id, this.turns());
      await this.loadChats();
    } catch (error) {
      this.chatError.set(String(error));
      this.question = question;
    } finally {
      this.sending.set(false);
    }
  }

  async vote(turn: Turn, vote: -1 | 1) {
    try {
      await request('/turns/' + turn.id + '/feedback', { vote });
      this.turns.update(turns => turns.map(item => item.id === turn.id ? { ...item, vote } : item));
      this.sessionTurns.set(this.chatId(), this.turns());
    } catch (error) {
      this.chatError.set(String(error));
    }
  }

  async copy(answer: string) {
    try {
      await navigator.clipboard.writeText(answer);
    } catch (error) {
      this.chatError.set(String(error));
    }
  }

  workerBusy(folder: IndexFolder) {
    return Boolean(this.indexJobs()[folder]?.running || this.index()?.workers?.[folder]);
  }

  async reindex(folder: IndexFolder) {
    if (this.workerBusy(folder)) return;
    const lines: string[] = [];
    let warnings = false;
    let status = 'Starting index worker…';
    const update = (running: boolean) =>
      this.indexJobs.update(jobs => ({ ...jobs, [folder]: { running, lines: [...lines], status } }));
    update(true);
    try {
      const error = await runJob<string | null>('/index', { folder }, event => {
        if (event.type !== 'line') return;
        if (lines.length === 30) lines.shift();
        lines.push(event.value);
        warnings ||= /^(A document)|failed: [1-9]/.test(event.value);
        status = 'Indexing…';
        update(true);
      });
      status = error ?? (warnings ? 'Indexing completed with warnings.' : 'Indexing complete.');
      await Promise.all([this.loadFiles(), this.refresh(), this.refreshIndex()]);
    } catch (error) {
      status = String(error);
    } finally {
      update(false);
    }
  }

  format(value: unknown) {
    return JSON.stringify(value, null, 2);
  }
}

void bootstrapApplication(Workspace);
