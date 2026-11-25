import { useCallback, useEffect, useRef, useState } from 'react';
import { onAdminDataChanged } from '../shell/adminEvents';
import type { BrimLoad } from './brimFormat';
import { applyResponse, initialStore, shouldPoll, viewOf, type BrimStore } from './brimLoadState';

const POLL_MS = 4000;

/**
 * Loads a BRIM page's data and keeps it current: on mount, on window focus, after any admin change (a move, a
 * finished processing run), and every few seconds while `isBusy(data)` says background classification is still
 * running (not while the tab is hidden; focus reloads). Responses are numbered, so a late response for an earlier
 * request or another folder never replaces newer figures. A failed refresh keeps the figures shown, says so, and
 * polling carries on (brimLoadState.ts).
 */
export function useBrimData<T>(
  fetcher: () => Promise<T>,
  initial: BrimLoad<T> | undefined,
  isBusy: (data: T) => boolean,
  key: string,
) {
  const [store, setStore] = useState<BrimStore<T>>(() => initialStore(key, initial));
  const fetcherRef = useRef(fetcher);
  const keyRef = useRef(key);
  const seqRef = useRef(0);
  const mounted = useRef(true);

  useEffect(() => {
    fetcherRef.current = fetcher;
    keyRef.current = key;
  });

  const load = useCallback(async () => {
    seqRef.current += 1;
    const seq = seqRef.current;
    try {
      const data = await fetcherRef.current();
      if (mounted.current) setStore((current) => applyResponse(current, { key, seq, ok: true, data }, keyRef.current));
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Could not load BRIM knowledge.';
      if (mounted.current) setStore((current) => applyResponse(current, { key, seq, ok: false, message }, keyRef.current));
    }
  }, [key]);

  useEffect(() => {
    mounted.current = true;
    keyRef.current = key;
    void load();
    const unsubscribe = onAdminDataChanged(() => void load());
    const onFocus = () => void load();
    window.addEventListener('focus', onFocus);
    return () => {
      mounted.current = false;
      unsubscribe();
      window.removeEventListener('focus', onFocus);
    };
  }, [key, load]);

  const poll = shouldPoll(store, key, isBusy);
  useEffect(() => {
    if (!poll) return;
    const timer = window.setTimeout(() => {
      if (typeof document === 'undefined' || !document.hidden) void load();
    }, POLL_MS);
    return () => window.clearTimeout(timer);
  }, [poll, store, load]);

  const { state, refreshFailed } = viewOf(store, key);
  const retry = () => {
    setStore(initialStore<T>(key));
    return load();
  };

  return { state, refreshFailed, load, retry };
}
