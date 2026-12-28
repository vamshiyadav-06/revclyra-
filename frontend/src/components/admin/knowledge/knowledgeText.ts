/** Display text for Knowledge Intelligence values. Pure functions: the page shows backend values only. */
import type { KnowledgeCheck, KnowledgeCheckLimits, KnowledgeSourceInfo, KnowledgeUpdateDetail, KnowledgeUpdateSummary } from '../../../services/api';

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
  ARCHIVED: 'Archived',
};

export type Tone = 'brand' | 'success' | 'warn' | 'danger' | 'neutral' | 'violet';

export const BADGE: Record<Tone, string> = {
  success: 'org-badge org-badge-active', warn: 'org-badge org-badge-warn', danger: 'org-badge org-badge-danger',
  brand: 'org-badge org-badge-brand', violet: 'org-badge', neutral: 'org-badge',
};

export function stateTone(state: string): Tone {
  if (state === 'PUBLISHED') return 'success';
  if (state === 'PENDING_APPROVAL' || state === 'ON_HOLD' || state === 'QUARANTINED') return 'warn';
  if (state === 'FAILED' || state === 'REJECTED') return 'danger';
  if (state === 'APPROVED' || state === 'PROCESSING' || state === 'VALIDATING') return 'brand';
  return 'neutral';
}

/** Failed updates, and duplicate or irrelevant findings, can be archived (the server checks the same rule). */
export const canArchive = (update: Pick<KnowledgeUpdateSummary, 'state' | 'classification'>): boolean =>
  update.state === 'FAILED'
  || (update.state === 'DISCOVERED' && (update.classification === 'IRRELEVANT' || update.classification === 'DUPLICATE'));

export const DELETE_MESSAGE = 'This permanently deletes the selected archived updates and cannot be undone.';

/** The archive confirmation for several updates. */
export function bulkArchiveMessage(updates: Pick<KnowledgeUpdateSummary, 'state'>[]): string {
  const failed = updates.filter((update) => update.state === 'FAILED').length;
  return `${updates.length} updates leave the default list and stay available under the Archived filter. Nothing is deleted, and the knowledge base does not change. ${
    failed > 0 ? `${failed} of them failed: they can no longer be retried, and these revisions are not proposed again. ` : ''}Archiving cannot be undone here.`;
}

/** "3 updates archived." or "3 of 5 updates archived. Failed: REF (reason)". */
export function bulkSummary(verb: 'archived' | 'deleted', result: { done: number; failed: { ref: string; error: string }[] }): string {
  const total = result.done + result.failed.length;
  const noun = total === 1 ? 'update' : 'updates';
  if (result.failed.length === 0) return `${total} ${noun} ${verb}.`;
  return `${result.done} of ${total} ${noun} ${verb}, ${result.failed.length} failed: ${
    result.failed.map((f) => `${f.ref} (${codeMessage(f.error).replace(/\.$/, '')})`).join('; ')}.`;
}

/** The text of the archive confirmation. A failed update also loses its Retry. */
export const archiveMessage = (update: Pick<KnowledgeUpdateSummary, 'state' | 'title'>): string =>
  `"${update.title}" leaves the default list and stays available under the Archived filter. Nothing is deleted, and the knowledge base does not change. ${
    update.state === 'FAILED' ? 'It can no longer be retried, and this revision is not proposed again. ' : ''}Archiving cannot be undone here.`;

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
  auto_discovery: 'Automatic discovery',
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
  not_in_production: 'Not already in the knowledge base',
  retrieval_evaluation: 'Retrieval quality kept or improved (document-specific evaluation)',
  // Recorded before the document-specific evaluation replaced them; kept to show older validations.
  retrieval_relevance: 'Retrieval relevance',
  regression: 'Existing quality preserved',
};

/** Where an update's document is. Staging is private: hidden from Documents, Ingestion and chat until published. */
export const STAGING_LABELS: Record<string, string> = {
  none: 'not processed yet',
  staging: 'private staging (not in Documents, Ingestion or chat)',
  production: 'published in the knowledge base',
  retired: 'replaced or rolled back (no longer used in chat)',
  removed: 'staging removed; the record, evaluation and history are kept',
};

export function stagingText(staging: { status: string; chunks: number } | null | undefined): string | null {
  if (!staging) return null;
  const label = STAGING_LABELS[staging.status] ?? staging.status;
  return staging.status === 'staging' || staging.status === 'production' ? `${label}, ${staging.chunks} passages` : label;
}

export function checkResult(passed: boolean | null): string {
  if (passed === true) return 'Passed';
  if (passed === false) return 'Failed';
  return 'Not run';
}

export const KB_STATE_LABELS: Record<string, string> = {
  active: 'in the knowledge base', staged: 'not published', superseded: 'replaced by a newer revision', rolled_back: 'rolled back',
};

const RETRIEVAL_CHECKS = ['retrieval_evaluation'];
const LEGACY_RETRIEVAL_CHECKS = ['retrieval_relevance', 'regression'];

/** The recorded checks plus the retrieval checks that were skipped because an earlier one failed. */
export function checksWithSkipped(checks: KnowledgeCheck[]): KnowledgeCheck[] {
  if (!checks.some((check) => check.passed === false)) return checks;
  // A validation recorded with the old retrieval checks is completed with those, not with the new check.
  const names = checks.some((check) => LEGACY_RETRIEVAL_CHECKS.includes(check.name)) ? LEGACY_RETRIEVAL_CHECKS : RETRIEVAL_CHECKS;
  return [...checks, ...names.filter((name) => !checks.some((check) => check.name === name))
    .map((name) => ({ name, passed: null, mandatory: true }))];
}

const percent = (value: unknown) => (typeof value === 'number' ? `${Math.round(value * 100)}%` : 'not recorded');

/** What a failed check measured, one line each, from the recorded detail. Unknown formats give no line. */
export function checkFindings(check: KnowledgeCheck, limits?: KnowledgeCheckLimits | null): string[] {
  const detail = check.detail;
  if (check.passed !== false) return [];
  if (typeof detail === 'string') {
    const exception = /^could not run \((\w+)\)$/.exec(detail);
    return [exception ? `Could not run: ${exception[1]}` : detail];
  }
  const list = Array.isArray(detail) ? detail : [];
  const facts = (detail && typeof detail === 'object' && !Array.isArray(detail) ? detail : {}) as Record<string, unknown>;
  switch (check.name) {
    case 'brim_relevance':
      return typeof detail === 'number' ? [`Relevance: ${percent(detail)}${limits ? `. Required: ${percent(limits.relevance_min)}` : ''}`] : [];
    case 'chunks_indexed':
      return typeof detail === 'number' ? [`${detail} passages were indexed.`] : [];
    case 'source_authorization':
      return list.map((code) => codeMessage(String(code)));
    case 'knowledge_conflicts':
      return list.map((c: { identifier?: string; claim?: string }) => `${c.identifier ?? ''}: ${c.claim ?? ''}`);
    case 'technical_identifiers':
      return Array.isArray(facts.unverified) && facts.unverified.length > 0 ? [`Not verified: ${facts.unverified.join(', ')}`] : [];
    case 'vector_compatibility':
      return facts.chunks == null ? [] : [`${facts.base_vectors} of ${facts.chunks} passages have a base vector, ${facts.profile_vectors} a ${facts.profile} vector.`];
    case 'retrieval_relevance': {
      const rows = list as { query: string; best_new_similarity: number; kth_active_similarity: number; in_top_k: boolean }[];
      if (rows.length === 0) return Array.isArray(detail) ? ['No test question could be built from the update.'] : [];
      return rows.map((row) => {
        const low = limits != null && row.best_new_similarity < limits.probe_min_similarity;
        const result = !row.in_top_k ? 'not among the top results' : low ? 'similarity too low' : 'found';
        // -1 is recorded when the knowledge base returned fewer results than the list holds.
        const toBeat = row.kth_active_similarity >= 0 ? `. Last listed result: ${percent(row.kth_active_similarity)}` : '';
        return `"${row.query}": ${result}. Similarity: ${percent(row.best_new_similarity)}${
          limits ? `. Required: ${percent(limits.probe_min_similarity)}` : ''}${toBeat}`;
      });
    }
    case 'retrieval_evaluation': {
      const failures = Array.isArray(facts.failures) ? (facts.failures as { message?: string; code?: string }[]) : [];
      return failures.map((failure) => failure.message ?? failure.code ?? '').filter(Boolean);
    }
    case 'regression': {
      if (typeof facts.displacement !== 'number') return [];
      const lines = [`New content ranked first for ${percent(facts.displacement)} of ${facts.questions} existing questions${
        limits ? `. Allowed: ${percent(limits.max_displacement)}` : ''}`];
      if (facts.hit_rate_measured) {
        lines.push(`Known answers found less often: ${percent(facts.hit_rate_drop)}${limits ? `. Allowed: ${percent(limits.max_regression_drop)}` : ''}`);
      }
      return lines;
    }
    default:
      return [];
  }
}

/** Source settings an approval depends on: what is wrong and what to enable under Manage. */
export const REQUIREMENTS: Record<string, { problem: string; enable: string }> = {
  SOURCE_NOT_FOUND: { problem: 'The source of this update no longer exists.', enable: '' },
  SOURCE_NOT_AUTHORIZED: { problem: 'Authorization is missing.', enable: 'Set Authorization to "Authorized".' },
  NO_COLLECT_PERMISSION: { problem: 'Collect permission is disabled.', enable: 'Select "Collect (download) content".' },
  NO_STORE_PERMISSION: { problem: 'Store permission is disabled.', enable: 'Select "Store content".' },
  NO_EMBED_PERMISSION: { problem: 'Embed into knowledge base permission is disabled.', enable: 'Select "Embed into the knowledge base".' },
  NO_REDISTRIBUTE_PERMISSION: {
    problem: 'Show in answers permission is disabled: after publication only administrators see this content.',
    enable: 'Select "Show in answers to regular users" to include everyone.',
  },
};

export const FAILURE_STAGES: Record<string, string> = {
  download: 'Download',
  validation: 'Validation',
  registration: 'Document registration',
  parsing: 'Parsing',
  ingestion: 'Parsing, chunking or embedding (the exact step was not recorded)',
};

/** Short server codes (e.g. REVISION_CHANGED) as a sentence for an alert. */
export function codeMessage(code: string): string {
  if (code.startsWith('SOURCE_NOT_READY: ')) {
    const missing = code.slice('SOURCE_NOT_READY: '.length).split(', ');
    return `This update cannot be processed yet. ${missing.map((m) => `${REQUIREMENTS[m]?.problem ?? m} ${REQUIREMENTS[m]?.enable ?? ''}`.trim()).join(' ')}`;
  }
  const known: Record<string, string> = {
    REVISION_CHANGED: 'The source changed after you opened this update. Reload it and review the new revision.',
    APPROVAL_EXPIRED: 'The approval window for this update has ended.',
    ALREADY_DECIDED: 'Another administrator already decided this update.',
    NOT_AWAITING_APPROVAL: 'This update no longer waits for a decision.',
    ONLY_IRRELEVANT_CAN_BE_ARCHIVED: 'Only failed updates and findings classified as duplicate or irrelevant can be archived.',
    ONLY_ARCHIVED_CAN_BE_DELETED: 'Only archived updates can be deleted.',
    DOCUMENT_FILE_DELETE_FAILED: 'The stored document file could not be removed, so nothing was deleted. Try again.',
    UPDATE_NOT_FOUND: 'This update no longer exists.',
    EXPERT_CONFIRMATION_NOT_APPLICABLE: 'Expert confirmation only applies to unverified identifiers, not to conflicts.',
    EMAIL_DISABLED: 'Email is not configured (KI_EMAIL_PROVIDER).',
    ADMIN_NOT_A_CONFIGURED_RECIPIENT: 'Your address is not in KI_EMAIL_ADMIN_RECIPIENTS.',
    CONNECTOR_NOT_AVAILABLE: 'This access mechanism has no connector; it cannot be enabled.',
    ENABLE_REQUIRES_AUTHORIZED_DISCOVERY: 'Enable a source only after it is authorized with discovery permission.',
    POLLING_REQUIRES_COLLECT_PERMISSION: 'Checking listed documents or emails requires collect permission.',
    URL_NOT_ON_APPROVED_SAP_DOMAIN: 'Every URL must be https on an approved SAP domain.',
    NO_PAGE_OR_KEYWORDS_CONFIGURED: 'Enter the official page or at least one search keyword.',
    INVALID_KEYWORDS: 'Use at most 30 keywords of up to 80 characters each.',
    ROBOTS_DISALLOWED: 'The site does not allow automated reading (robots.txt).',
    ROBOTS_UNAVAILABLE: 'The site rules (robots.txt) could not be read, so the site was not read.',
    OFFICIAL_PAGE_UNAVAILABLE: 'The official page could not be read.',
    NO_DOCUMENT_LINKS_FOUND: 'The official page contains no readable document links.',
    SEARCH_NOT_AVAILABLE: 'Search is not available. Check WEB_SEARCH_API_KEY.',
    SEARCH_FAILED: 'The search failed.',
    SEARCH_PARTLY_FAILED: 'The search failed for some keywords.',
    SCAN_TIME_LIMIT: 'The scan reached its time limit before all keywords were searched.',
    TEXT_PROVIDER_NOT_AVAILABLE: 'The text provider is not available. Check WEB_SEARCH_API_KEY.',
    TEXT_PROVIDER_FAILED: 'The text provider failed; the documents are read in the next scan.',
    SOURCE_NOT_READY: 'A source setting required for approval is missing.',
    CANNOT_RETRY: 'Only a failed update whose revision was approved can be retried.',
    SOURCE_NOT_AUTHORIZED: 'The source was not authorized.',
    NO_COLLECT_PERMISSION: 'Collect permission was not granted.',
    NO_STORE_PERMISSION: 'Store permission was not granted.',
    NO_EMBED_PERMISSION: 'Embed permission was not granted.',
    APPROVAL_NOT_FOR_THIS_REVISION: 'The approval was given for another revision.',
    SOURCE_UNAVAILABLE: 'Download failed: the source did not return the document after several attempts.',
    SOURCE_UNAVAILABLE_RETRYING: 'The source did not return the document; RevClyra tries again.',
    STAGED_CONTENT_MISSING: 'The stored copy of the document is missing.',
    INTEGRITY_CHECK_FAILED: 'The stored copy does not match the revision that was found.',
    DOCUMENT_REGISTRATION_FAILED: 'The document could not be registered for processing.',
    DUPLICATE_CONTENT: 'The same content is already in the knowledge base.',
    VALIDATION_FAILED: 'Quality checks failed.',
    INGESTION_FAILED: 'Processing the document failed.',
    INGESTION_CANCELLED: 'Processing the document was cancelled.',
    PAGE_LIMIT_EXCEEDED: 'The document has more pages than allowed.',
    FILE_MISSING: 'The document file is missing.',
    EXTRACTION_FAILED: 'The text of the document could not be read.',
    NO_READABLE_TEXT: 'The document contains no readable text.',
    OUT_OF_MEMORY: 'The server ran out of memory.',
    PROCESSING_ERROR: 'An unexpected processing error occurred; details are in the server log.',
    WORKER_LOST: 'The processing worker stopped unexpectedly.',
    DOCUMENT_DELETED: 'The document was deleted during processing.',
    SOURCE_DOES_NOT_ACCEPT_UPLOADS: 'Uploads need an authorized administrator-upload source.',
  };
  return known[code] ?? code.replace(/_/g, ' ').toLowerCase().replace(/^./, (c) => c.toUpperCase());
}

export const inProgress = (state: string): boolean => ['APPROVED', 'PROCESSING', 'VALIDATING'].includes(state);

/** The steps after approval. The server reports 20% when the document is handed to ingestion. */
export function progressSteps(state: string, progress: number): { label: string; status: 'done' | 'current' | 'todo' }[] {
  const current = state === 'PUBLISHED' ? 5 : state === 'VALIDATING' ? 3 : state === 'PROCESSING' && progress >= 20 ? 2 : 1;
  return ['Approved', 'Source check', 'Chunking and embedding', 'Quality validation', 'Published']
    .map((label, i) => ({ label, status: i < current ? 'done' : i === current ? 'current' : 'todo' }));
}

/** What publishing this update would do, from its recorded history. */
export function proposedChange(update: Pick<KnowledgeUpdateDetail, 'previous_update_ref' | 'analysis'>): string {
  const base = update.previous_update_ref
    ? `New revision of the document in ${update.previous_update_ref}` : 'Adds this document to the knowledge base';
  const changed = update.analysis.changed_identifiers ?? [];
  return changed.length > 0 ? `${base}. Changed identifiers: ${changed.slice(0, 10).join(', ')}` : base;
}

export function validationWarnings(update: Pick<KnowledgeUpdateDetail, 'analysis' | 'requires_expert'>): string[] {
  const unverified = update.analysis.unverified_identifiers ?? [];
  const warnings = [];
  if (unverified.length > 0) warnings.push(`Identifiers not found in verified knowledge: ${unverified.slice(0, 20).join(', ')}`);
  if (update.requires_expert) warnings.push('Expert review will be required before publication.');
  return warnings;
}

export function approvalReasons(update: Pick<KnowledgeUpdateDetail, 'classification' | 'analysis'>): string[] {
  const reasons = [`Classified as ${update.classification}. Content from an SAP source is published only after an administrator approves it.`];
  const conflicts = update.analysis.conflicts?.length ?? 0;
  if (conflicts > 0) reasons.push(`It conflicts with verified knowledge in ${conflicts} place(s).`);
  if (update.analysis.unverified_identifiers?.length) reasons.push('It contains identifiers that could not be verified.');
  return reasons;
}

type FormValues = Record<string, string | number | boolean>;

/** Catalog values for the fields an administrator has not filled in yet. Access, interval and permissions are
 * suggested only for a source that was never configured; a saved value is never replaced. */
export function recommendedValues(source: KnowledgeSourceInfo): { values: FormValues; labels: string[] } {
  const rec = source.recommended;
  const values: FormValues = {};
  const labels: string[] = [];
  if (!rec) return { values, labels };
  if (source.access_mechanism === 'not_configured') {
    values.access_mechanism = rec.access_mechanism;
    values.sync_interval_hours = rec.sync_interval_hours;
    labels.push('access mechanism', 'check interval');
    if (rec.permissions.length > 0 && !Object.values(source.permissions).some(Boolean)) {
      for (const permission of rec.permissions) values[`may_${permission}`] = true;
      labels.push('permissions');
    }
  }
  if (!source.official_location) {
    values.official_location = rec.official_location;
    labels.push('official page');
  }
  if (!source.config.keywords?.length) {
    values.keywords = rec.keywords.join('\n');
    if ((values.access_mechanism ?? source.access_mechanism) === 'auto_discovery') labels.push('search keywords');
  }
  if (source.notes_are_placeholder) {
    values.usage_notes = rec.usage_notes;
    labels.push('notes');
  }
  return { values, labels };
}

const PROVIDER_LABELS: Record<string, string> = { official_page: 'Official page', sap_help_search: 'SAP Help search' };

/** What the last discovery scan found and what needs attention, one line each. */
export function discoveryLines(discovery: NonNullable<KnowledgeSourceInfo['discovery']>): string[] {
  const { last_scan: scan, documents } = discovery;
  if (!scan) return ['Not scanned yet'];
  const total = Object.values(documents).reduce((sum, n) => sum + n, 0);
  const lines = [`${total} documents known; last scan: ${scan.new} new, ${scan.updated} updated`];
  if (documents.pending) lines.push(`${documents.pending} waiting to be read in the next scans`);
  if (documents.failed) lines.push(`${documents.failed} could not be read`);
  if (documents.no_access) {
    lines.push(`${documents.no_access} found but not readable: the site does not allow direct reading${
      discovery.text_extraction_enabled ? '' : ' and KI_DISCOVERY_EXTRACT_ENABLED is off'}`);
  }
  for (const [name, result] of Object.entries(scan.providers)) {
    if (result.error) lines.push(`${PROVIDER_LABELS[name] ?? name}: ${codeMessage(result.error)}`);
  }
  if (scan.text_error) lines.push(codeMessage(scan.text_error));
  return lines;
}

export function formatWhen(iso: string | null | undefined): string {
  if (!iso) return '—';
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString();
}

export const EVAL_VERDICTS: Record<string, { label: string; tone: Tone }> = {
  improved: { label: 'Improved', tone: 'success' },
  maintained: { label: 'Maintained', tone: 'success' },
  regressed: { label: 'Regressed', tone: 'danger' },
  not_measured: { label: 'Not measured', tone: 'neutral' },
};

export const EVAL_PROFILE_LABELS: [key: 'topics' | 'modules' | 'business_objects' | 'tcodes' | 'tables' | 'apis' | 'headings' | 'concepts', label: string][] = [
  ['topics', 'SAP topics'], ['modules', 'Modules'], ['business_objects', 'Business objects'], ['tcodes', 'Transactions (T-Codes)'],
  ['tables', 'Tables'], ['apis', 'APIs and function modules'], ['headings', 'Headings'], ['concepts', 'Important concepts'],
];

export const EVAL_QUESTION_KINDS: Record<string, string> = {
  tcode: 'Transaction', table: 'Table', api: 'API', business_object: 'Business object', heading: 'Heading',
  concept: 'Concept', title: 'Title', control: 'Control',
};

/** A 0-1 score with two decimals, or "–" when it is not defined for the question. */
export const score = (value: number | null | undefined): string => (typeof value === 'number' ? value.toFixed(2) : '–');

/** "+0.12" / "-0.03" / "±0.00"; "–" when either side is undefined. */
export function signedDelta(value: number | null | undefined): string {
  if (typeof value !== 'number') return '–';
  if (Math.abs(value) < 0.005) return '±0.00';
  return `${value > 0 ? '+' : ''}${value.toFixed(2)}`;
}

/** The tone of a change: a drop beyond `allowed` is a failure, any other drop a warning. */
export function deltaTone(value: number | null | undefined, allowed = 0): Tone {
  if (typeof value !== 'number' || Math.abs(value) < 0.005) return 'neutral';
  if (value > 0) return 'success';
  return value < -allowed - 1e-9 ? 'danger' : 'warn';
}
