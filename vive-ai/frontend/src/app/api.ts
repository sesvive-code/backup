import { HttpClient } from '@angular/common/http';
import { Injectable, inject, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';

@Injectable({ providedIn: 'root' })
export class Api {
  private readonly http = inject(HttpClient);
  private readonly access = signal(sessionStorage.getItem('sesvive-access') ?? '');
  readonly connected = this.access.asReadonly();

  connect(value: string) {
    const token = value.trim();
    if (token) sessionStorage.setItem('sesvive-access', token);
    else sessionStorage.removeItem('sesvive-access');
    this.access.set(token);
  }

  private headers() {
    return this.access() ? { Authorization: 'Bearer ' + this.access() } : {};
  }

  get<T>(path: string) {
    return firstValueFrom(this.http.get<T>('/api' + path, { headers: this.headers() as Record<string, string> }));
  }

  post<T>(path: string, body: unknown) {
    return firstValueFrom(this.http.post<T>('/api' + path, body, { headers: this.headers() as Record<string, string> }));
  }

  async watch(path: string, abort: AbortSignal, onEvent: (event: Job) => void) {
    const response = await fetch('/api' + path, { headers: this.headers() as HeadersInit, signal: abort });
    if (!response.ok || !response.body) throw new Error('The progress stream is unavailable.');
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let pending = '';
    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        pending += value;
        const blocks = pending.split('\n\n');
        pending = blocks.pop() ?? '';
        for (const block of blocks) {
          if (block.startsWith('data: ')) onEvent(JSON.parse(block.slice(6)) as Job);
        }
      }
    } finally {
      await reader.cancel().catch(() => {});
    }
  }
}

export interface Job {
  id: number;
  kind: string;
  status: string;
  done: number;
  total?: number;
  error?: string;
  result?: Record<string, unknown>;
}

export interface Entry {
  id: number;
  name?: string;
  code?: string;
  kind?: string;
  path?: string;
  status?: string;
  fingerprint?: string;
  location?: Record<string, unknown>;
  data?: Record<string, unknown>;
  result?: unknown;
}

