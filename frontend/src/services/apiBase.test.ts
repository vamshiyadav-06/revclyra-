/// <reference types="node" />
import { readFileSync } from 'node:fs';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { API_BASE_URL, DEFAULT_API_BASE_URL, resolveApiBaseUrl } from './apiBase';
import { apiBrimFolder, apiGetChats, apiGetDocuments, apiMoveDocumentCategory, apiReclassifyBrim } from './api';

afterEach(() => vi.unstubAllGlobals());

const stubFetch = (body: unknown) => {
  const fetchMock = vi.fn(async () => new Response(JSON.stringify(body), { status: 200 }));
  vi.stubGlobal('fetch', fetchMock);
  vi.stubGlobal('localStorage', { getItem: () => null, setItem: () => undefined, removeItem: () => undefined });
  return fetchMock;
};

const requestedUrl = (fetchMock: ReturnType<typeof stubFetch>) =>
  (fetchMock.mock.calls[0] as unknown as [string])[0];

describe('API base URL (deployment)', () => {
  it('defaults to the same-origin /api path, so any deployed host works without a rebuild', () => {
    expect(DEFAULT_API_BASE_URL).toBe('/api');
    expect(resolveApiBaseUrl(undefined)).toBe('/api');
    expect(resolveApiBaseUrl(null)).toBe('/api');
    expect(resolveApiBaseUrl('')).toBe('/api');
    expect(resolveApiBaseUrl('   ')).toBe('/api');
  });

  it('uses a configured VITE_API_BASE_URL without trailing slashes', () => {
    expect(resolveApiBaseUrl('https://api.example.com/api')).toBe('https://api.example.com/api');
    expect(resolveApiBaseUrl('https://api.example.com/api/')).toBe('https://api.example.com/api');
    expect(resolveApiBaseUrl(' /backend/api// ')).toBe('/backend/api');
  });

  it('is not configured in the test build, so requests stay relative', () => {
    expect(API_BASE_URL).toBe('/api');
  });

  it('no source file hard-codes the development backend address any more', () => {
    for (const file of ['./api.ts', './apiBase.ts', '../components/chat/RAGInspectorPanel.tsx']) {
      const source = readFileSync(new URL(file, import.meta.url), 'utf-8');
      expect(source, file).not.toContain('localhost:8000');
    }
  });
});

describe('query strings built without new URL()', () => {
  it('lists chats with search and project filters', async () => {
    const fetchMock = stubFetch([]);
    await apiGetChats('dunning run', 'p1');
    expect(requestedUrl(fetchMock)).toBe('/api/chats?search=dunning+run&project_id=p1');
  });

  it('lists all chats without a query string', async () => {
    const fetchMock = stubFetch([]);
    await apiGetChats();
    expect(requestedUrl(fetchMock)).toBe('/api/chats');
  });

  it('keeps the document filters: status "all", empty search and page 0 are left out', async () => {
    const fetchMock = stubFetch({ documents: [], total: 0 });
    await apiGetDocuments({ status: 'all', search: '', page: 0, page_size: 0 });
    expect(requestedUrl(fetchMock)).toBe('/api/documents');
  });

  it('sends the document filters that are set', async () => {
    const fetchMock = stubFetch({ documents: [], total: 0 });
    await apiGetDocuments({ status: 'failed', search: 'billing', page: 2, page_size: 50 });
    expect(requestedUrl(fetchMock)).toBe('/api/documents?status=failed&search=billing&page=2&page_size=50');
  });
});

describe('BRIM knowledge folder API', () => {
  it('requests one folder by id under /api/knowledge/brim', async () => {
    const fetchMock = stubFetch({ id: 'fica', documents: [], topics: [] });
    await apiBrimFolder('fica');
    expect(requestedUrl(fetchMock)).toBe('/api/knowledge/brim/categories/fica');
  });

  it('moves a document, and resets it with a null category', async () => {
    const fetchMock = stubFetch({ document_id: 'd1', category: 'som', source: 'auto' });
    await apiMoveDocumentCategory('d1', null);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('/api/knowledge/brim/documents/d1/category');
    expect(init.method).toBe('PATCH');
    expect(init.body).toBe('{"category":null}');
  });

  it('reclassify posts and reports a refused run with the server message', async () => {
    vi.stubGlobal('localStorage', { getItem: () => null, setItem: () => undefined, removeItem: () => undefined });
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ detail: 'Reclassification is already running.' }), { status: 409 })));
    await expect(apiReclassifyBrim()).rejects.toThrow('Reclassification is already running.');
  });
});
