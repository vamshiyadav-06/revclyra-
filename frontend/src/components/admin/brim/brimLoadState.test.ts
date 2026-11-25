import { describe, expect, it } from 'vitest';
import { applyResponse, initialStore, shouldPoll, viewOf } from './brimLoadState';

type Data = { busy: boolean; n: number };
const busy = (d: Data) => d.busy;

describe('BRIM page load state', () => {
  it('keeps the figures and keeps polling after a failed refresh (checkpoint 4 review H2)', () => {
    let store = initialStore<Data>('som');
    store = applyResponse(store, { key: 'som', seq: 1, ok: true, data: { busy: true, n: 1 } }, 'som');
    const failed = applyResponse(store, { key: 'som', seq: 2, ok: false, message: 'Server error' }, 'som');
    expect(failed).not.toBe(store); // a new object, so the poll effect schedules again
    expect(viewOf(failed, 'som')).toEqual({ state: { status: 'ready', data: { busy: true, n: 1 } }, refreshFailed: true });
    expect(shouldPoll(failed, 'som', busy)).toBe(true);
    const recovered = applyResponse(failed, { key: 'som', seq: 3, ok: true, data: { busy: false, n: 2 } }, 'som');
    expect(viewOf(recovered, 'som').refreshFailed).toBe(false);
    expect(shouldPoll(recovered, 'som', busy)).toBe(false);
  });

  it('ignores a response older than the one already shown (checkpoint 4 review M1)', () => {
    let store = initialStore<Data>('som');
    store = applyResponse(store, { key: 'som', seq: 4, ok: true, data: { busy: false, n: 4 } }, 'som');
    const stale = applyResponse(store, { key: 'som', seq: 3, ok: true, data: { busy: false, n: 3 } }, 'som');
    expect(stale).toBe(store);
  });

  it("ignores the previous folder's response after switching folders", () => {
    let store = initialStore<Data>('ci');
    store = applyResponse(store, { key: 'cc', seq: 2, ok: true, data: { busy: false, n: 2 } }, 'cc');
    const late = applyResponse(store, { key: 'ci', seq: 1, ok: true, data: { busy: false, n: 1 } }, 'cc');
    expect(late).toBe(store);
    expect(viewOf(late, 'cc').state).toEqual({ status: 'ready', data: { busy: false, n: 2 } });
  });

  it('shows loading for a folder whose data has not arrived yet', () => {
    const store = applyResponse(initialStore<Data>('ci'), { key: 'ci', seq: 1, ok: true, data: { busy: true, n: 1 } }, 'ci');
    expect(viewOf(store, 'cc').state).toEqual({ status: 'loading' });
    expect(shouldPoll(store, 'cc', busy)).toBe(false);
  });

  it('shows the error when nothing has loaded yet', () => {
    const store = applyResponse(initialStore<Data>('som'), { key: 'som', seq: 1, ok: false, message: 'Unknown BRIM folder.' }, 'som');
    expect(viewOf(store, 'som')).toEqual({ state: { status: 'error', message: 'Unknown BRIM folder.' }, refreshFailed: false });
  });
});
