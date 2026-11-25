import type { BrimCategoryId, BrimCoverage, BrimFolderDocument, BrimTopic, BrimTopicStatus } from '../../../services/api';

/** Loading state of a BRIM page; tests pass a settled state in directly. */
export type BrimLoad<T> = { status: 'loading' } | { status: 'ready'; data: T } | { status: 'error'; message: string };

export const BRIM_CATEGORY_IDS: BrimCategoryId[] = ['som', 'cc', 'ci', 'fica', 'cm', 'rar', 'cross_module', 'unclassified'];

export const BRIM_CATEGORY_NAMES: Record<BrimCategoryId, string> = {
  som: 'SOM: Subscription Order Management',
  cc: 'CC: Convergent Charging',
  ci: 'CI: Convergent Invoicing',
  fica: 'FI-CA: Contract Accounts Receivable & Payable',
  cm: 'CM: Convergent Mediation',
  rar: 'RAR: Revenue Accounting & Reporting',
  cross_module: 'Cross-Module Integration',
  unclassified: 'Unclassified Documents',
};

/** True only for the eight folder ids (never for object keys such as "__proto__"). */
export function isBrimCategory(value: string | undefined): value is BrimCategoryId {
  return value !== undefined && (BRIM_CATEGORY_IDS as string[]).includes(value);
}

/** Value of the "Reset to automatic" choice in a document's folder list. */
export const RESET_TO_AUTOMATIC = '__automatic';

export type MovePlan = { kind: 'none' } | { kind: 'reset' } | { kind: 'move'; category: BrimCategoryId };

/** What applying a picked folder would do. Picking the automatic folder of a moved document is a reset. */
export function planMove(doc: Pick<BrimFolderDocument, 'category' | 'auto_category' | 'source'>, picked: string): MovePlan {
  if (picked === RESET_TO_AUTOMATIC) return doc.source === 'manual' ? { kind: 'reset' } : { kind: 'none' };
  if (picked === doc.category || !isBrimCategory(picked)) return { kind: 'none' };
  if (doc.source === 'manual' && picked === doc.auto_category) return { kind: 'reset' };
  return { kind: 'move', category: picked };
}

/** The four evidence levels (spec §10.7). Keyword evidence only: never "covered" or "complete". */
export const TOPIC_STATUS_LABELS: Record<BrimTopicStatus, string> = {
  matching: 'Matching evidence',
  requires_verification: 'Requires verification',
  limited: 'Limited evidence',
  none: 'No matching evidence',
};

export const TOPIC_STATUS_BADGE: Record<BrimTopicStatus, string> = {
  matching: 'org-badge org-badge-active',
  requires_verification: 'org-badge org-badge-warn',
  limited: 'org-badge org-badge-warn',
  none: 'org-badge org-badge-danger',
};

const REVIEW_ORDER: Record<BrimTopicStatus, number> = { none: 0, limited: 1, requires_verification: 2, matching: 3 };

export function sortTopicsForReview(topics: BrimTopic[]): BrimTopic[] {
  return [...topics].sort((a, b) => REVIEW_ORDER[a.status] - REVIEW_ORDER[b.status] || a.label.localeCompare(b.label));
}

export function formatBytes(bytes: number): string {
  if (!bytes || bytes < 1024) return `${Math.max(0, Math.round(bytes || 0))} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(1)} ${units[unit]}`;
}

export function confidenceLabel(confidence: number | null | undefined): 'High' | 'Medium' | 'Low' | null {
  if (confidence === null || confidence === undefined) return null;
  if (confidence >= 0.6) return 'High';
  if (confidence >= 0.35) return 'Medium';
  return 'Low';
}

export function coverageHeadline(coverage: BrimCoverage): string {
  return `${coverage.percent}% of topics with matching evidence`;
}

/** What is still missing in a folder, most serious first. */
export function coverageGaps(coverage: BrimCoverage): string {
  if (!coverage.total) return 'No checklist topics';
  const parts = [
    coverage.none ? `${coverage.none} with no evidence` : '',
    coverage.limited ? `${coverage.limited} limited` : '',
    coverage.requires_verification ? `${coverage.requires_verification} to verify` : '',
  ].filter(Boolean);
  return parts.length ? parts.join(' · ') : 'Every topic has matching evidence';
}

export const plural = (count: number, one: string, many = `${one}s`) => `${count.toLocaleString()} ${count === 1 ? one : many}`;
