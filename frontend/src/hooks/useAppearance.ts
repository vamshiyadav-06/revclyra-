import { useCallback, useEffect, useState } from 'react';

/** The one appearance implementation (storage key, values and event shared with public/theme-init.js); every
 * layout and the Settings page use it, so all screens stay in sync. */
export type Appearance = 'light' | 'dark' | 'system';

const STORAGE_KEY = 'clyptus-appearance';
const CHANGE_EVENT = 'theme-change';

const hasWindow = () => typeof window !== 'undefined';

export function readAppearance(): Appearance {
  try {
    // globalThis is window in the browser; it also lets server-side renders and tests read the preference.
    const saved = globalThis.localStorage?.getItem(STORAGE_KEY) ?? null;
    return saved === 'light' || saved === 'dark' || saved === 'system' ? saved : 'light';
  } catch {
    return 'light';
  }
}

export function applyAppearance(appearance: Appearance = readAppearance()) {
  if (!hasWindow() || typeof document === 'undefined') return;
  const prefersDark = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-color-scheme: dark)').matches;
  document.documentElement.classList.toggle('dark', appearance === 'dark' || (appearance === 'system' && prefersDark));
}

/** Current appearance plus a setter that persists it and notifies the rest of the app. */
export function useAppearance(): [Appearance, (next: Appearance) => void] {
  const [appearance, setAppearanceState] = useState<Appearance>(readAppearance);

  useEffect(() => {
    if (!hasWindow()) return;
    const sync = () => {
      const current = readAppearance();
      setAppearanceState(current);
      applyAppearance(current);
    };
    sync();
    const media = typeof window.matchMedia === 'function' ? window.matchMedia('(prefers-color-scheme: dark)') : null;
    window.addEventListener('storage', sync);
    window.addEventListener(CHANGE_EVENT, sync);
    media?.addEventListener('change', sync);
    return () => {
      window.removeEventListener('storage', sync);
      window.removeEventListener(CHANGE_EVENT, sync);
      media?.removeEventListener('change', sync);
    };
  }, []);

  const setAppearance = useCallback((next: Appearance) => {
    if (!hasWindow()) return;
    try {
      window.localStorage.setItem(STORAGE_KEY, next);
    } catch {
      /* storage blocked: still apply for this page view */
    }
    setAppearanceState(next);
    applyAppearance(next);
    window.dispatchEvent(new Event(CHANGE_EVENT));
  }, []);

  return [appearance, setAppearance];
}
