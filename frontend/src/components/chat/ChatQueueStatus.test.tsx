import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({ apiGetLlmQueue: vi.fn(), apiCancelLlmQueueTicket: vi.fn() }));
vi.mock('../../services/api', () => api);

import type { LlmQueueTicket } from '../../services/api';
import { ChatQueueStatus } from './ChatQueueStatus';
import { QUEUE_SETTLE_MS, estimatedWaitSeconds, pollQueue, queueLine } from './chatQueue';

const ticket = (over: Partial<LlmQueueTicket> = {}): LlmQueueTicket => ({
  id: 't1', position: 0, status: 'queued', retry_at: 1012.2, expires_at: 1030, ...over,
});

afterEach(() => {
  vi.useRealTimers();
  vi.clearAllMocks();
});

describe('chat queue status text', () => {
  it('shows the position in line and the estimated wait on the server clock', () => {
    expect(estimatedWaitSeconds(ticket(), 1000)).toBe(13);
    expect(estimatedWaitSeconds(ticket({ retry_at: null }), 1000)).toBeNull();
    expect(queueLine(ticket(), 1000)).toBe('Waiting for AI capacity. You are next in line · estimated wait about 13 s');
    expect(queueLine(ticket({ position: 2, retry_at: null }), 1000)).toBe('Waiting for AI capacity. Position 3 in line');
    expect(queueLine(ticket({ retry_at: 990 }), 1000)).toContain('starting shortly');
  });

  it('explains processing and interrupted answers', () => {
    expect(queueLine(ticket({ status: 'processing' }), 1000)).toBe('Capacity is available. Starting your answer…');
    expect(queueLine(ticket({ status: 'interrupted', position: -1 }), 1000)).toContain('send your question again');
  });

  it('renders nothing while no answer is waiting (the chat layout is unchanged)', () => {
    expect(renderToStaticMarkup(<ChatQueueStatus active={false} />)).toBe('');
  });
});

describe('queue polling', () => {
  it('refreshes while an answer runs, one request at a time, and stops cleanly', async () => {
    vi.useFakeTimers();
    let resolveLoad: () => void = () => {};
    const load = vi.fn(() => new Promise<void>((resolve) => { resolveLoad = resolve; }));
    const stop = pollQueue(true, 2000, load);
    expect(load).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(5000);
    expect(load).toHaveBeenCalledTimes(1); // the first load has not finished: no second request
    resolveLoad();
    await vi.advanceTimersByTimeAsync(2000);
    expect(load).toHaveBeenCalledTimes(2);
    const signal = (load.mock.calls[1] as unknown as [AbortSignal])[0];
    stop();
    expect(signal.aborted).toBe(true);
    resolveLoad();
    await vi.advanceTimersByTimeAsync(10000);
    expect(load).toHaveBeenCalledTimes(2); // nothing after stop
  });

  it('checks once after the answer ends (an interrupted answer is reported then)', async () => {
    vi.useFakeTimers();
    const load = vi.fn(() => Promise.resolve());
    const stop = pollQueue(false, 2000, load);
    expect(load).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(QUEUE_SETTLE_MS);
    expect(load).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(20000);
    expect(load).toHaveBeenCalledTimes(1);
    stop();
  });

  it('keeps polling after a failed refresh', async () => {
    vi.useFakeTimers();
    const load = vi.fn(() => Promise.reject(new Error('offline')).catch(() => undefined));
    const stop = pollQueue(true, 1000, load);
    await vi.advanceTimersByTimeAsync(3100);
    expect(load.mock.calls.length).toBeGreaterThanOrEqual(3);
    stop();
  });
});
