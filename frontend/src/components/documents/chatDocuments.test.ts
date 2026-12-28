import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import type { GeneratedDocument } from '../../types';
import { ChatDocumentsStore } from './chatDocuments';
import { makeDoc } from './testDocuments';

const A = 'a'.repeat(32);
const B = 'b'.repeat(32);
const C = 'c'.repeat(32);

const flush = async () => {
  for (let i = 0; i < 5; i += 1) await Promise.resolve();
};

describe('chat documents', () => {
  let responses: Record<string, GeneratedDocument[]>;
  let list: Mock<(chatId: string) => Promise<GeneratedDocument[]>>;
  let retry: Mock<(fileId: string) => Promise<GeneratedDocument>>;
  let store: ChatDocumentsStore;

  beforeEach(() => {
    vi.useFakeTimers();
    responses = {};
    list = vi.fn(async (chatId: string) => responses[chatId] ?? []);
    retry = vi.fn(async (id: string) => makeDoc({ id, status: 'pending' }));
    store = new ChatDocumentsStore({ list, retry }, { pollMs: 1000, maxPolls: 5, maxMissingPolls: 2 });
  });
  afterEach(() => {
    store.dispose();
    vi.useRealTimers();
  });

  it('restores a reopened conversation without opening anything', async () => {
    responses['chat-1'] = [makeDoc({ id: A }), makeDoc({ id: B, filename: 'Annex.docx' })];
    store.setChat('chat-1');
    await flush();
    const state = store.getState();
    expect(list).toHaveBeenCalledWith('chat-1');
    expect(state.loaded).toBe(true);
    expect(state.documents.map((doc) => doc.id)).toEqual([A, B]);
    expect(state.openId).toBeNull();
    vi.advanceTimersByTime(10_000);
    expect(list).toHaveBeenCalledTimes(1); // nothing in progress: no polling
  });

  it('polls while a preview is prepared and opens it automatically when it is ready', async () => {
    responses['chat-1'] = [];
    store.setChat('chat-1');
    await flush();
    // A new answer links a Word document whose preview is still being converted.
    responses['chat-1'] = [makeDoc({ id: A, status: 'pending' })];
    store.setLinkedIds([A]);
    await flush();
    expect(store.getState().documents[0].preview.status).toBe('pending');
    expect(store.getState().openId).toBeNull();

    responses['chat-1'] = [makeDoc({ id: A, status: 'processing' })];
    vi.advanceTimersByTime(1000);
    await flush();
    expect(store.getState().openId).toBeNull();

    responses['chat-1'] = [makeDoc({ id: A, status: 'ready' })];
    vi.advanceTimersByTime(1000);
    await flush();
    expect(store.getState().openId).toBe(A);

    // Closed by the user: it does not reopen on later refreshes.
    store.close();
    await store.refresh();
    expect(store.getState().openId).toBeNull();
    const calls = list.mock.calls.length;
    vi.advanceTimersByTime(10_000);
    expect(list.mock.calls.length).toBe(calls); // ready: polling stopped
  });

  it('opens the newest of several documents that finish together', async () => {
    responses['chat-1'] = [makeDoc({ id: A, status: 'pending' }), makeDoc({ id: B, status: 'pending' })];
    store.setChat('chat-1');
    await flush();
    responses['chat-1'] = [makeDoc({ id: A }), makeDoc({ id: B })];
    vi.advanceTimersByTime(1000);
    await flush();
    expect(store.getState().openId).toBe(B);
    store.open(A);
    expect(store.getState().openId).toBe(A);
    store.open(C); // unknown ids are ignored
    expect(store.getState().openId).toBe(A);
  });

  it('opens a new document that arrives ready, but not documents restored with the chat', async () => {
    responses['chat-1'] = [makeDoc({ id: A })];
    store.setChat('chat-1');
    await flush();
    expect(store.getState().openId).toBeNull();
    responses['chat-1'] = [makeDoc({ id: A }), makeDoc({ id: B, format: 'pdf', filename: 'Overview.pdf' })];
    store.setLinkedIds([A, B]);
    await flush();
    expect(store.getState().openId).toBe(B);
  });

  it('keeps asking briefly for a linked file the server has not listed yet', async () => {
    store.setChat('chat-1');
    await flush();
    store.setLinkedIds([A]);
    await flush();
    vi.advanceTimersByTime(1000);
    await flush();
    vi.advanceTimersByTime(1000);
    await flush();
    vi.advanceTimersByTime(5000);
    await flush();
    expect(list).toHaveBeenCalledTimes(4); // first list, the new link, then two retries only
  });

  it('gives up polling a preview that never finishes', async () => {
    responses['chat-1'] = [makeDoc({ id: A, status: 'processing' })];
    store.setChat('chat-1');
    await flush();
    for (let i = 0; i < 20; i += 1) {
      vi.advanceTimersByTime(1000);
      await flush();
    }
    expect(list).toHaveBeenCalledTimes(6); // first list + maxPolls
  });

  it('switching chats drops the previous chat, its panel and late answers', async () => {
    let release: (docs: GeneratedDocument[]) => void = () => {};
    list.mockImplementationOnce(() => new Promise<GeneratedDocument[]>((resolve) => { release = resolve; }));
    store.setChat('chat-1');
    store.setChat('chat-2');
    responses['chat-2'] = [];
    await flush();
    release([makeDoc({ id: A })]);
    await flush();
    expect(store.getState().chatId).toBe('chat-2');
    expect(store.getState().documents).toEqual([]);
    expect(store.getState().openId).toBeNull();
  });

  it('retries a failed preview and opens it when the new conversion is ready', async () => {
    responses['chat-1'] = [makeDoc({ id: A, status: 'failed' })];
    store.setChat('chat-1');
    await flush();
    store.open(A);
    await store.retry(A);
    expect(retry).toHaveBeenCalledWith(A);
    expect(store.getState().documents[0].preview.status).toBe('pending');
    responses['chat-1'] = [makeDoc({ id: A })];
    vi.advanceTimersByTime(1000);
    await flush();
    expect(store.getState().documents[0].preview.status).toBe('ready');
    expect(store.getState().openId).toBe(A);
  });

  it('reports a failed list without losing the documents already shown', async () => {
    responses['chat-1'] = [makeDoc({ id: A })];
    store.setChat('chat-1');
    await flush();
    list.mockRejectedValueOnce(new Error('Could not load the documents of this chat.'));
    await store.refresh();
    expect(store.getState().error).toBe('Could not load the documents of this chat.');
    expect(store.getState().documents.map((doc) => doc.id)).toEqual([A]);
  });
});
