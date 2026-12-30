import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { Api } from './api';

describe('Workspace API', () => {
  beforeEach(() => {
    sessionStorage.clear();
    TestBed.configureTestingModule({ providers: [provideHttpClient(), provideHttpClientTesting()] });
  });

  afterEach(() => TestBed.inject(HttpTestingController).verify());

  it('sends the configured bearer token only as an authorization header', async () => {
    const api = TestBed.inject(Api);
    api.connect(' browser-test-token ');
    const response = api.get<{ status: string }>('/system/status');
    const request = TestBed.inject(HttpTestingController).expectOne('/api/system/status');
    expect(request.request.headers.get('Authorization')).toBe('Bearer browser-test-token');
    request.flush({ status: 'ready' });
    await expect(response).resolves.toEqual({ status: 'ready' });
  });

  it('drops session credentials on disconnect', async () => {
    const api = TestBed.inject(Api);
    api.connect('browser-test-token');
    api.connect('');
    const response = api.get('/health');
    const request = TestBed.inject(HttpTestingController).expectOne('/api/health');
    expect(request.request.headers.has('Authorization')).toBe(false);
    expect(sessionStorage.getItem('sesvive-access')).toBeNull();
    request.flush({ status: 'running' });
    await response;
  });
});
