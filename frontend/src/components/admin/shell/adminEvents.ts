/**
 * A browser event the account panels fire after a change that affects admin summaries
 * (approve/reject/status change/new code, unlock key issued), so the notification bell and the
 * dashboard reload their real counts instead of showing stale ones.
 */
const ADMIN_DATA_CHANGED = 'clyptus-admin-data-changed';

export function notifyAdminDataChanged() {
  if (typeof window !== 'undefined') window.dispatchEvent(new Event(ADMIN_DATA_CHANGED));
}

export function onAdminDataChanged(listener: () => void): () => void {
  if (typeof window === 'undefined') return () => undefined;
  window.addEventListener(ADMIN_DATA_CHANGED, listener);
  return () => window.removeEventListener(ADMIN_DATA_CHANGED, listener);
}
