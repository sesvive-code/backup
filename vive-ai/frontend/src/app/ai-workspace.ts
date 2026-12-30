import { Component, DestroyRef, Injectable, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { KeyValuePipe } from '@angular/common';
import { Api, Entry, Job } from './api';
import { AnswerGraph, Dependency } from './answer-graph';

type Citation = { source_id: number; entity_id?: number; code?: string; path: string; location?: { page?: number; line?: number }; excerpt?: string; kind?: string };
type Finding = {
  factors?: Record<string, string>;
  changes?: { kind: string; code: string; change: string }[];
  validation?: { checks?: string[]; findings?: { issue: string; severity: string }[] };
};
type Result = { answer?: string; source_citations?: Citation[]; findings?: Finding[]; dependency_paths?: Dependency[] };
type Turn = { question: string; context?: string; result?: Result; error?: string };
type Conversation = { id: number; title: string; turns: Turn[] };

@Injectable({ providedIn: 'root' })
class ConversationHistory {
  readonly items = signal<Conversation[]>([]);
  readonly active = signal<Conversation | null>(null);

  constructor() {
    const api = inject(Api);
    effect(() => {
      api.connected();
      this.items.set([]);
      this.active.set(null);
    });
  }
}

@Component({
  imports: [FormsModule, RouterLink, AnswerGraph, KeyValuePipe],
  templateUrl: './ai-workspace.html',
  styleUrl: './ai-workspace.scss',
})
export class AiWorkspace {
  readonly api = inject(Api);
  private readonly conversations = inject(ConversationHistory);
  readonly suggestions = [
    ['Explain a ratebook', 'Explain the selected ratebook and its purpose.'],
    ['Understand rating logic', 'How do rate routines and tables work together?'],
    ['Analyze Gosu code', 'Explain how the Personal Auto rating engine uses rate routines.'],
    ['Find dependencies', 'Find dependencies for the selected ratebook.'],
    ['Compare ratebooks', 'Compare the current and previous ratebook editions.'],
    ['Analyze change impact', 'What could be affected by a change to a Collision deductible factor?'],
    ['Generate test cases', 'Suggest regression tests for the selected rating context and cite the evidence.'],
    ['Validate a ratebook', 'Identify potential validation issues in the selected ratebook.'],
    ['Prepare migration', 'What should be checked before preparing this ratebook for migration?'],
  ];
  readonly books = signal<Entry[]>([]);
  readonly history = this.conversations.items;
  readonly active = this.conversations.active;
  readonly progress = signal('');
  question = '';
  bookId: number | null = null;
  private request?: AbortController;

  constructor() {
    inject(DestroyRef).onDestroy(() => this.request?.abort());
    effect(() => {
      const token = this.api.connected();
      this.request?.abort();
      this.progress.set('');
      this.books.set([]);
      this.question = '';
      this.bookId = null;
      if (token) void this.loadBooks(token);
    });
  }

  private async loadBooks(token: string) {
    try {
      const books = await this.api.get<Entry[]>('/ratebooks?limit=500');
      if (this.api.connected() === token) this.books.set(books);
    } catch {
      // Questions can still run without a ratebook context.
    }
  }

  switchTo(conversation: Conversation | null) {
    this.request?.abort();
    this.progress.set('');
    this.active.set(conversation);
    this.question = '';
  }

  private save(conversation: Conversation) {
    this.active.set(conversation);
    this.history.update(items => [conversation, ...items.filter(item => item.id !== conversation.id)]);
  }

  async submit() {
    const question = this.question.trim();
    if (!question || this.progress() || !this.api.connected()) return;
    const request = new AbortController();
    this.request = request;
    const book = this.books().find(item => item.id === this.bookId);
    const turn: Turn = { question, context: book?.name };
    const previous = this.active();
    const conversation: Conversation = {
      id: previous?.id ?? Date.now(), title: previous?.title ?? question,
      turns: [...(previous?.turns ?? []), turn],
    };
    this.save(conversation);
    this.question = '';
    this.progress.set('Understanding your request…');
    const settle = (update: Partial<Turn>) => {
      if (request.signal.aborted) return;
      this.save({ ...conversation, turns: [...conversation.turns.slice(0, -1), { ...turn, ...update }] });
    };
    try {
      const detail = book ? await this.api.get<Entry & { file_id: number }>('/ratebooks/' + book.id) : null;
      if (request.signal.aborted) return;
      const context = detail ? { ratebook_id: detail.id, file_id: detail.file_id,
        edition: String(detail.data?.['BookEdition'] ?? '') || undefined } : {};
      const job = await this.api.post<Job>('/agent/execute', { query: question, ...context });
      if (request.signal.aborted) return;
      const path = '/agent/executions/' + job.id;
      if (job.status === 'queued' || job.status === 'running') {
        await this.api.watch(path + '/events', request.signal, event => {
          this.progress.set(event.status === 'queued' ? 'Waiting to start…' : event.done < 2 ?
            'Finding relevant rating information…' : 'Checking evidence and preparing your answer…');
        });
      }
      if (request.signal.aborted) return;
      const execution = await this.api.get<Job>(path);
      const result = execution.result as Result | undefined;
      settle(result?.answer ? { result } : { error: 'The request did not complete. Check the AI model and try again.' });
    } catch (error) {
      const detail = (error as { error?: { detail?: unknown } }).error?.detail;
      settle({ error: typeof detail === 'string' ? detail : 'The request failed. Check the API connection and try again.' });
    } finally {
      if (!request.signal.aborted) this.progress.set('');
    }
  }

  exportTurn(turn: Turn) {
    const url = URL.createObjectURL(new Blob([JSON.stringify(turn, null, 2)], { type: 'application/json' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'sesvive-rating-answer.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

}
