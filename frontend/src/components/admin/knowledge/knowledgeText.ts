/** Display text for Knowledge Intelligence values. Pure functions: the page shows backend values only. */

export const STATE_LABELS: Record<string, string> = {
  DISCOVERED: 'Recorded (not proposed)',
  PENDING_APPROVAL: 'Pending approval',
  APPROVED: 'Approved, starting',
  REJECTED: 'Rejected',
  ON_HOLD: 'On hold',
  PROCESSING: 'Processing',
  VALIDATING: 'Validating',
  PUBLISHED: 'Published',
  FAILED: 'Failed',
  QUARANTINED: 'Needs expert review',
  EXPIRED: 'Approval expired',
  SUPERSEDED: 'Superseded by a newer revision',
  ROLLED_BACK: 'Rolled back',
};

export type Tone = 'brand' | 'success' | 'warn' | 'danger' | 'neutral' | 'violet';

export function stateTone(state: string): Tone {
  if (state === 'PUBLISHED') return 'success';
  if (state === 'PENDING_APPROVAL' || state === 'ON_HOLD' || state === 'QUARANTINED') return 'warn';
  if (state === 'FAILED' || state === 'REJECTED') return 'danger';
  if (state === 'APPROVED' || state === 'PROCESSING' || state === 'VALIDATING') return 'brand';
  return 'neutral';
}

export const FRESHNESS_LABELS: Record<string, string> = {
  not_configured: 'Not configured',
  not_authorized: 'Not authorized',
  pending_approval: 'Update pending approval',
  unavailable: 'Source temporarily unavailable',
  unknown: 'Freshness unknown',
  stale: 'Stale (checks overdue)',
  published: 'Update published',
  new_information: 'New information detected',
  checked_no_changes: 'Checked, no changes',
};

export function freshnessTone(freshness: string): Tone {
  if (freshness === 'checked_no_changes' || freshness === 'published') return 'success';
  if (freshness === 'pending_approval' || freshness === 'new_information') return 'warn';
  if (freshness === 'unavailable' || freshness === 'stale') return 'danger';
  return 'neutral';
}

export const MECHANISM_LABELS: Record<string, string> = {
  admin_upload: 'Administrator upload',
  http_document: 'Listed official documents',
  email_subscription: 'Official notification email',
  official_api: 'Official API (no connector)',
  licensed_feed: 'Licensed feed (no connector)',
  not_configured: 'Not configured',
};

export const CHECK_LABELS: Record<string, string> = {
  source_authorization: 'Source authorization',
  content_integrity: 'Content integrity',
  brim_relevance: 'SAP BRIM relevance',
  chunks_indexed: 'Passages indexed',
  vector_compatibility: 'Vector compatibility',
  access_control: 'Access control',
  knowledge_conflicts: 'No conflict with verified knowledge',
  technical_identifiers: 'Technical identifiers verified',
  retrieval_relevance: 'Retrieval relevance',
  regression: 'Existing quality preserved',
};

export function checkResult(passed: boolean | null): string {
  if (passed === true) return 'Passed';
  if (passed === false) return 'Failed';
  return 'Not run';
}

/** Short server codes (e.g. REVISION_CHANGED) as a sentence for an alert. */
export function codeMessage(code: string): string {
  const known: Record<string, string> = {
    REVISION_CHANGED: 'The source changed after you opened this update. Reload it and review the new revision.',
    APPROVAL_EXPIRED: 'The approval window for this update has ended.',
    ALREADY_DECIDED: 'Another administrator already decided this update.',
    NOT_AWAITING_APPROVAL: 'This update no longer waits for a decision.',
    EXPERT_CONFIRMATION_NOT_APPLICABLE: 'Expert confirmation only applies to unverified identifiers, not to conflicts.',
    EMAIL_DISABLED: 'Email is not configured (KI_EMAIL_PROVIDER).',
    ADMIN_NOT_A_CONFIGURED_RECIPIENT: 'Your address is not in KI_EMAIL_ADMIN_RECIPIENTS.',
    CONNECTOR_NOT_AVAILABLE: 'This access mechanism has no connector; it cannot be enabled.',
    ENABLE_REQUIRES_AUTHORIZED_DISCOVERY: 'Enable a source only after it is authorized with discovery permission.',
    POLLING_REQUIRES_COLLECT_PERMISSION: 'Checking listed documents or emails requires collect permission.',
    URL_NOT_ON_APPROVED_SAP_DOMAIN: 'Every URL must be https on an approved SAP domain.',
    SOURCE_DOES_NOT_ACCEPT_UPLOADS: 'Uploads need an authorized administrator-upload source.',
  };
  return known[code] ?? code.replace(/_/g, ' ').toLowerCase().replace(/^./, (c) => c.toUpperCase());
}

export function formatWhen(iso: string | null | undefined): string {
  if (!iso) return '—';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString();
}
