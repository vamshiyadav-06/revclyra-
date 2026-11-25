import { useEffect, useState } from 'react';

/** Reads a JSON value from localStorage; falls back when storage is unavailable (tests, private mode). */
export function readStored<T>(key: string, fallback: T): T {
  if (typeof window === 'undefined') return fallback;
  try {
    const raw = window.localStorage.getItem(key);
    return raw === null ? fallback : (JSON.parse(raw) as T);
  } catch {
    return fallback;
  }
}

export function writeStored<T>(key: string, value: T) {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* storage blocked: the preference simply lasts for this page view */
  }
}

/** A UI preference (sidebar compact mode, open categories) kept in localStorage. Never used for data. */
export function usePersistentState<T>(key: string, fallback: T, initialise?: (stored: T) => T) {
  const [value, setValue] = useState<T>(() => {
    const stored = readStored(key, fallback);
    return initialise ? initialise(stored) : stored;
  });
  useEffect(() => writeStored(key, value), [key, value]);
  return [value, setValue] as const;
}
