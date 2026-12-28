import type { LlmUsageTotals } from '../../services/api';

/** "2 min ago" style age of an epoch-seconds timestamp, or "never". */
export function ago(epochSeconds: number | null | undefined, now: number): string {
  if (!epochSeconds) return 'never';
  const seconds = Math.max(0, Math.round(now - epochSeconds));
  if (seconds < 60) return `${seconds} s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  return `${Math.floor(seconds / 86400)} d ago`;
}

/** Estimated cost; unknown when calls had no configured price (never shown as $0). */
export function costText(usage: Pick<LlmUsageTotals, 'estimated_cost_usd' | 'calls_with_unknown_cost' | 'requests'>): string {
  if (!usage.requests) return '—';
  const known = `$${usage.estimated_cost_usd.toFixed(usage.estimated_cost_usd < 1 ? 4 : 2)}`;
  if (usage.calls_with_unknown_cost && !usage.estimated_cost_usd) return 'unknown (no price)';
  return usage.calls_with_unknown_cost ? `${known} est. + ${usage.calls_with_unknown_cost} unpriced` : `${known} est.`;
}

/** "Usage counted since 15:31 ..." for the metrics footer; explains why counters can be zero after a restart. */
export function countingSinceText(since: number | null | undefined, shared: boolean): string {
  if (!since) return '';
  const when = new Date(since * 1000).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' });
  return shared
    ? `Usage counted since ${when} (shared through Redis).`
    : `Usage counted since ${when}, when this backend process started: counts are kept in memory, so a restart or auto-reload clears them (set REDIS_URL to keep them).`;
}
