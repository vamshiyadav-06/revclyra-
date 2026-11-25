import type { BrimLoad } from './brimFormat';

/**
 * What a BRIM page has loaded, for which folder (`key`), and from which request (`seq`). Pure, so the ordering
 * and failure rules are testable without a DOM (checkpoint 4 review H2, M1).
 */
export interface BrimStore<T> {
  key: string;
  seq: number;
  load: BrimLoad<T>;
  /** The last refresh failed while older figures are still shown. */
  refreshFailed: boolean;
}

export type BrimResponse<T> =
  | { key: string; seq: number; ok: true; data: T }
  | { key: string; seq: number; ok: false; message: string };

export function initialStore<T>(key: string, initial?: BrimLoad<T>): BrimStore<T> {
  return { key, seq: 0, load: initial ?? { status: 'loading' }, refreshFailed: false };
}

/**
 * Applies one response. A response for another folder, or older than the one already applied, is ignored (the same
 * object is returned). A failed refresh keeps the figures already shown but always returns a new object, so polling
 * carries on.
 */
export function applyResponse<T>(store: BrimStore<T>, response: BrimResponse<T>, currentKey: string): BrimStore<T> {
  if (response.key !== currentKey) return store;
  if (store.key === response.key && response.seq < store.seq) return store;
  if (response.ok) return { key: response.key, seq: response.seq, load: { status: 'ready', data: response.data }, refreshFailed: false };
  if (store.key === response.key && store.load.status === 'ready') return { ...store, seq: response.seq, refreshFailed: true };
  return { key: response.key, seq: response.seq, load: { status: 'error', message: response.message }, refreshFailed: false };
}

export function viewOf<T>(store: BrimStore<T>, key: string): { state: BrimLoad<T>; refreshFailed: boolean } {
  return store.key === key ? { state: store.load, refreshFailed: store.refreshFailed } : { state: { status: 'loading' }, refreshFailed: false };
}

export function shouldPoll<T>(store: BrimStore<T>, key: string, isBusy: (data: T) => boolean): boolean {
  return store.key === key && store.load.status === 'ready' && isBusy(store.load.data);
}
