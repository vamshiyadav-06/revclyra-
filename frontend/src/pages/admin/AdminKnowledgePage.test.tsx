import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import type { KnowledgeRetrievalEvaluation, KnowledgeSourceInfo, KnowledgeStatus, KnowledgeUpdateDetail, KnowledgeUpdateSummary, KnowledgeVersionInfo } from '../../services/api';
import { ADMIN_PAGE_ELEMENTS } from './adminRoutes';
import { AdminKnowledgePage, DeleteMessage, SelectionToolbar, SourceEditor, type KnowledgePageData } from './AdminKnowledgePage';
import { forEachKnowledgeUpdate } from '../../services/bulkKnowledgeUpdates';
import { KnowledgeDecisionDialog } from '../../components/admin/knowledge/KnowledgeDecisionDialog';
import { KnowledgeUpdateView } from '../../components/admin/knowledge/KnowledgeUpdateDetail';
import { CHECK_LABELS, STATE_LABELS, archiveMessage, bulkArchiveMessage, bulkSummary, canArchive, checkFindings, checksWithSkipped, checkResult, codeMessage, discoveryLines, freshnessTone, progressSteps,
  deltaTone, recommendedValues, signedDelta, stateTone } from '../../components/admin/knowledge/knowledgeText';

const source = (over: Partial<KnowledgeSourceInfo> = {}): KnowledgeSourceInfo => ({
  id: 's1', key: 'sap_cc', name: 'SAP Convergent Charging', product_category: 'Convergent Charging',
  official_location: null, access_mechanism: 'not_configured', connector_available: false,
  authorization_status: 'unauthorized',
  permissions: { discover: false, collect: false, store: false, embed: false, redistribute: false, train: false },
  usage_notes: null, allowed_groups: [], config: {}, enabled: false, sync_interval_hours: 24, status: 'idle',
  last_checked_at: null, last_success_at: null, last_change_at: null, next_check_at: null, consecutive_failures: 0,
  last_error_code: null, pending_updates: 0, last_published_at: null, freshness: 'not_authorized', ...over,
});

const status = (over: Partial<KnowledgeStatus> = {}): KnowledgeStatus => ({
  enabled: true,
  monitor: { running_here: true, active: true, paused: false, last_tick_at: null, last_tick_error: null, tick_seconds: 30,
    next_source_check_at: null },
  email: { provider: 'disabled', configured: false, status: null, checked_at: null, last_poll_at: null, recipients: 0,
    mode: 'immediate', reply_authentication_configured: false, sender_is_recipient: false, recipients_without_admin: 0,
    queued: 0, undeliverable: 0 },
  counts: { PENDING_APPROVAL: 2, ON_HOLD: 1, PUBLISHED: 4, FAILED: 1, QUARANTINED: 2 },
  knowledge_version: { number: 5, kind: 'publish', created_at: '2026-12-10T10:00:00+00:00' },
  sources: [source()],
  resources: { answers: { active: 0, waiting: 0, limit: 4 }, approval_expiry_hours: 168, max_sources_per_tick: 3 },
  ...over,
});

const update = (over: Partial<KnowledgeUpdateSummary> = {}): KnowledgeUpdateSummary => ({
  id: 'u1', ref: 'BRIM-UPD-0007', source: { id: 's1', key: 'sap_cc', name: 'SAP Convergent Charging' },
  title: 'CC release note', classification: 'NEW', state: 'PENDING_APPROVAL', state_changed_at: null,
  fingerprint: 'f'.repeat(64), sap_product: 'SAP Convergent Charging', sap_modules: ['CC'], sap_release: null,
  published_at: null, detected_at: '2026-12-10T09:00:00+00:00', relevance: 0.6, requires_expert: false,
  expires_at: null, progress: 0, error_code: null, approved_via: null, approved_at: null, version_id: null,
  awaiting_decision: true, ...over,
});

const version = (over: Partial<KnowledgeVersionInfo> = {}): KnowledgeVersionInfo => ({
  id: 'v1', number: 5, kind: 'publish', update_ref: 'BRIM-UPD-0003', sap_modules: ['CI'], approved_via: 'dashboard',
  chunks_added: 12, chunks_retired: 0, created_at: null, rolled_back_at: null, can_roll_back: true, checks: [], ...over,
});

const render = (data: KnowledgePageData) =>
  renderToStaticMarkup(
    <MemoryRouter initialEntries={['/admin/knowledge']}>
      <AdminKnowledgePage initial={data} />
    </MemoryRouter>,
  );
const text = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

describe('AdminKnowledgePage', () => {
  it('is a registered admin page', () => {
    expect(Object.keys(ADMIN_PAGE_ELEMENTS)).toContain('knowledge');
  });

  it('shows the server counts, not invented metrics', () => {
    const page = text(render({ status: status(), updates: [], versions: [], mail: { outbox: [], inbound: [] } }));
    expect(page).toMatch(/Pending approval\s+3\b/); // PENDING_APPROVAL + ON_HOLD
    expect(page).toMatch(/Published\s+4\b/);
    expect(page).toMatch(/Failed or in review\s+3\b/);
    expect(page).toMatch(/Knowledge version\s+5\b/);
  });

  it('says plainly when monitoring is off and does not claim current knowledge', () => {
    const page = text(render({ status: status({ enabled: false }) }));
    expect(page).toContain('Monitoring is switched off on this server');
    expect(page).toContain('does not claim its SAP knowledge is current');
  });

  it('shows email as not connected and reply approval as refused until authentication is configured', () => {
    const page = text(render({ status: status() }));
    expect(page).toContain('Not connected (KI_EMAIL_PROVIDER=disabled)');
    expect(page).toContain('Refused until KI_EMAIL_TRUSTED_AUTHSERV_ID is set');
    expect(render({ status: status() })).toMatch(/<button[^>]*disabled=""[^>]*>.*?Send test email/);
  });

  it('warns when replies would be refused: sender mailbox is an approver, or an approver has no admin account', () => {
    const connected = status().email;
    const ok = text(render({ status: status({ email: { ...connected, provider: 'smtp_imap', configured: true,
      recipients: 1, reply_authentication_configured: true } }) }));
    expect(ok).toContain('Enabled (sender authentication configured)');
    expect(ok).not.toContain('use a separate sender mailbox');
    const page = text(render({ status: status({ email: { ...connected, provider: 'smtp_imap', configured: true,
      recipients: 2, reply_authentication_configured: true, sender_is_recipient: true, recipients_without_admin: 1 } }) }));
    expect(page).toContain('Refused: KI_EMAIL_FROM is also an approver address');
    expect(page).toContain('use a separate sender mailbox');
    expect(page).toContain('1 without an active admin account');
    expect(page).not.toContain('Enabled (sender authentication configured)');
  });

  it('labels unauthorized sources and offers upload only on authorized upload sources', () => {
    const upload = source({ id: 's2', key: 'admin_upload', name: 'Administrator uploads', access_mechanism: 'admin_upload',
      authorization_status: 'authorized', enabled: true, freshness: 'checked_no_changes',
      permissions: { discover: true, collect: true, store: true, embed: true, redistribute: false, train: false } });
    const html = render({ status: status({ sources: [source(), upload] }) });
    expect(text(html)).toContain('Not authorized');
    expect(html.match(/type="file"/g)?.length).toBe(1);
  });

  it('shows what discovery found and why documents wait, and offers a sync', () => {
    const auto = source({ access_mechanism: 'auto_discovery', authorization_status: 'authorized', enabled: true,
      discovery: { text_extraction_enabled: false, documents: { pending: 0, checked: 3, no_access: 22, failed: 0 },
        last_scan: { at: '2026-12-16T06:00:00Z', found: 25, new: 2, updated: 1, text_error: null, providers: {
          official_page: { found: 0, error: 'ROBOTS_DISALLOWED' }, sap_help_search: { found: 25, error: null } } } } });
    const html = render({ status: status({ sources: [auto] }) });
    const page = text(html);
    expect(page).toContain('Automatic discovery');
    expect(page).toContain('25 documents known; last scan: 2 new, 1 updated');
    expect(page).toContain('22 found but not readable: the site does not allow direct reading and KI_DISCOVERY_EXTRACT_ENABLED is off');
    expect(page).toContain('Official page: The site does not allow automated reading (robots.txt).');
    expect(page).not.toContain('SAP Help search:');
    expect(html).toMatch(/<button[^>]*>\s*Sync\s*<\/button>/);
    expect(discoveryLines({ ...auto.discovery!, last_scan: null })).toEqual(['Not scanned yet']);
  });

  it('offers Archive only on failed updates and duplicate or irrelevant findings, and lists Archived as a filter', () => {
    const rows = [
      update({ id: 'new', ref: 'BRIM-UPD-0099', state: 'DISCOVERED', classification: 'NEW' }),
      update({ id: 'irr', ref: 'BRIM-UPD-0100', state: 'DISCOVERED', classification: 'IRRELEVANT' }),
      update({ id: 'dup', ref: 'BRIM-UPD-0101', state: 'DISCOVERED', classification: 'DUPLICATE' }),
      ...Object.keys(STATE_LABELS).filter((state) => state !== 'DISCOVERED')
        .flatMap((state) => ['NEW', 'IRRELEVANT', 'DUPLICATE'].map((classification) =>
          update({ id: `${state}-${classification}`, ref: `${state}-${classification}`, state, classification }))),
    ];
    const html = render({ status: status(), updates: rows });
    const allowed = ['irr', 'dup', 'FAILED-NEW', 'FAILED-IRRELEVANT', 'FAILED-DUPLICATE'];
    expect(rows.filter(canArchive).map((row) => row.id)).toEqual(allowed);
    expect([...html.matchAll(/aria-label="Archive ([^"]+)"/g)].map((m) => m[1]))
      .toEqual(rows.filter((row) => allowed.includes(row.id)).map((row) => row.ref));
    const filters = html.match(/<select id="ki-filter"[\s\S]*?<\/select>/)![0];
    expect([...filters.matchAll(/<option[^>]*>([^<]+)</g)].map((m) => m[1])).toEqual(['All', 'Pending approval',
      'In progress', 'Published', 'Failed', 'Conflicts / expert review', 'Closed', 'Archived']);
    expect(filters).toContain('value="ARCHIVED"');
  });

  it('warns that an archived failure cannot be retried, and only then', () => {
    expect(archiveMessage(update({ state: 'FAILED' }))).toContain('It can no longer be retried, and this revision is not proposed again.');
    for (const state of ['DISCOVERED', 'FAILED']) expect(archiveMessage(update({ state }))).toContain('Archiving cannot be undone here.');
    expect(archiveMessage(update({ state: 'DISCOVERED' }))).not.toContain('retried');
  });

  it('labels every value for the small-screen layout and keeps action names when only icons show', () => {
    const title = 'A long release note title that is shortened in the row';
    const html = render({ status: status(), updates: [update({ title }), update({ id: 'f', ref: 'REF-F', state: 'FAILED', awaiting_decision: false }),
      update({ id: 'i', ref: 'REF-I', state: 'DISCOVERED', classification: 'IRRELEVANT', awaiting_decision: false })] });
    const table = html.match(/<table class="org-table ki-updates">[\s\S]*?<\/table>/)![0];
    const headers = [...table.matchAll(/<th[^>]*>([^<]+)<\/th>/g)].map((m) => m[1]);
    const firstRow = table.match(/<tbody><tr>[\s\S]*?<\/tr>/)![0];
    // The first cell (reference and title) and the buttons need no label.
    expect([...firstRow.matchAll(/data-label="([^"]+)"/g)].map((m) => m[1])).toEqual(headers.slice(1, -1));
    expect(headers.at(-1)).toBe('Actions');
    expect(firstRow).toContain(`title="${title}"`);
    const actions = [...table.matchAll(/<button[^>]*class="adm-btn[^>]*>/g)].map((m) => m[0]);
    expect(actions).toHaveLength(6);
    for (const button of actions) {
      const name = button.match(/aria-label="(View details|Approve|Reject|Failure details|Archive) /)![1];
      expect(button).toContain(`title="${name}: `);
    }
  });

  it('lists updates with their state and offers rollback only where the server allows it', () => {
    const html = render({
      status: status(),
      updates: [update()],
      versions: [version(), version({ id: 'v0', number: 4, kind: 'rollback', can_roll_back: false })],
    });
    const page = text(html);
    expect(page).toContain('BRIM-UPD-0007');
    expect(html).toMatch(/BRIM-UPD-0007[\s\S]*Pending approval/);
    expect(page).toContain('Rollback of BRIM-UPD-0003');
    expect(page.match(/Roll back/g)?.length).toBe(1);
  });
});

const detail = (over: Partial<KnowledgeUpdateDetail> = {}): KnowledgeUpdateDetail => ({
  ...update(), summary: 'What: New.', canonical_url: 'https://help.sap.com/docs/x', item_key: 'k', analysis: {}, evaluation: {},
  events: [], readiness: { ready: true, missing: [], warnings: [] }, previous_update_ref: null, failure: null, ...over,
});
const view = (over: Partial<KnowledgeUpdateDetail> = {}) =>
  renderToStaticMarkup(<KnowledgeUpdateView detail={detail(over)} onAction={() => undefined} />);
const buttons = (html: string) => [...html.matchAll(/<button[^>]*>([\s\S]*?)<\/button>/g)].map((m) => text(m[1]).trim());
const blocked = { ready: false, missing: ['NO_EMBED_PERMISSION'], warnings: [] };

describe('administrator workflow', () => {
  it('offers Approve and Reject only while an update waits for a decision, and at least one action on every row', () => {
    const rows = Object.keys(STATE_LABELS).map((state) => update({ id: state, ref: `REF-${state}`, state,
      awaiting_decision: state === 'PENDING_APPROVAL' || state === 'ON_HOLD', error_code: state === 'FAILED' ? 'NO_EMBED_PERMISSION' : null }));
    const html = render({ status: status(), updates: rows });
    for (const action of ['Approve', 'Reject']) {
      expect([...html.matchAll(new RegExp(`aria-label="${action} (REF-[A-Z_]+)"`, 'g'))].map((m) => m[1]))
        .toEqual(['REF-PENDING_APPROVAL', 'REF-ON_HOLD']);
    }
    expect(html.match(/aria-label="Failure details of [^"]+"/g)).toEqual(['aria-label="Failure details of REF-FAILED"']);
    // Every state but FAILED opens its details here, "Needs expert review" included.
    expect([...html.matchAll(/aria-label="View details of REF-([A-Z_]+)"/g)].map((m) => m[1]))
      .toEqual(Object.keys(STATE_LABELS).filter((state) => state !== 'FAILED'));
    const archivable = render({ status: status(), updates: ['DUPLICATE', 'IRRELEVANT'].map((classification) =>
      update({ id: classification, ref: classification, state: 'DISCOVERED', classification, awaiting_decision: false })) });
    for (const page of [html, archivable]) {
      const cells = page.match(/<td class="ki-col-actions">[\s\S]*?<\/td>/g)!;
      expect(cells.filter((cell) => !cell.includes('<button'))).toEqual([]);
    }
    expect(text(html)).toContain('Embed permission was not granted.');
  });

  it('shows the recorded facts and links only https documents', () => {
    const html = view({ sap_release: '2025', requires_expert: true, previous_update_ref: 'BRIM-UPD-0002',
      analysis: { conflicts: [{ identifier: 'FKKINV_MA', claim: 'is a report' }], unverified_identifiers: ['ZZ_X'] } });
    const page = text(html);
    for (const fact of ['BRIM-UPD-0007', 'CC release note', 'SAP Convergent Charging', '2025', 'NEW', 'What: New.', '60% relevance',
      'New revision of the document in BRIM-UPD-0002', 'FKKINV_MA', 'ZZ_X', 'Why approval is required']) expect(page).toContain(fact);
    expect(html).toContain('href="https://help.sap.com/docs/x" target="_blank" rel="noopener noreferrer"');
    expect(view({ canonical_url: 'javascript:alert(1)' })).not.toContain('href=');
    expect(text(view())).toContain('not stated by the source');
  });

  it('blocks approval and names the setting to enable', () => {
    const html = view({ readiness: blocked });
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Approve<\/button>/);
    expect(html).toMatch(/<button(?![^>]*disabled)[^>]*>Reject<\/button>/);
    expect(text(html)).toContain('Embed into knowledge base permission is disabled. Select &quot;Embed into the knowledge base&quot;.');
    const warned = view({ readiness: { ready: true, missing: [], warnings: ['NO_REDISTRIBUTE_PERMISSION'] } });
    expect(text(warned)).toContain('Show in answers permission is disabled');
    expect(warned).toMatch(/<button(?![^>]*disabled)[^>]*>Approve<\/button>/);
    expect(codeMessage('SOURCE_NOT_READY: SOURCE_NOT_AUTHORIZED, NO_EMBED_PERMISSION'))
      .toMatch(/Authorization is missing\..*Embed into knowledge base permission is disabled\./);
  });

  it('asks for confirmation, with an optional reason only for a rejection', () => {
    const dialog = (decision: 'approve' | 'reject', over = {}) => renderToStaticMarkup(
      <KnowledgeDecisionDialog update={update(over)} decision={decision} busy={false} error={null} onConfirm={() => undefined} onCancel={() => undefined} />);
    expect(dialog('reject')).toMatch(/Reason \(optional\)[\s\S]*<textarea[^>]*maxLength="300"/i);
    expect(dialog('approve')).not.toContain('<textarea');
    expect(dialog('approve')).not.toContain('disabled=""');
    expect(dialog('approve', { readiness: blocked })).toMatch(/disabled=""[^>]*>Approve &amp; update/);
    expect(dialog('reject', { readiness: blocked })).not.toContain('disabled=""');
  });

  it('shows the recorded failure and Retry only where the server allows it', () => {
    const failure = { stage: 'validation', code: 'NO_EMBED_PERMISSION', failed_checks: [], at: '2026-12-16T09:00:00Z', can_retry: true };
    const failed = { state: 'FAILED', awaiting_decision: false, failure };
    const page = view(failed);
    expect(text(page)).toContain('Failed stage Validation Reason Embed permission was not granted. (NO_EMBED_PERMISSION)');
    expect(buttons(page)).toEqual(['Retry', 'Reject']);
    const unknown = view({ ...failed, failure: { stage: null, code: null, failed_checks: [], at: null, can_retry: false } });
    expect(text(unknown)).toContain('Failed stage not recorded Reason not recorded');
    expect(buttons(unknown)).toEqual(['Reject']);
    expect(text(view({ ...failed, failure: { ...failure, code: 'VALIDATION_FAILED', failed_checks: ['chunks_indexed'] } })))
      .toContain('Failed checks Passages indexed');
  });

  it('follows processing up to publication', () => {
    const current = (state: string, progress = 0) => progressSteps(state, progress).find((s) => s.status === 'current')?.label;
    expect([current('APPROVED'), current('PROCESSING', 10), current('PROCESSING', 45), current('VALIDATING', 75), current('PUBLISHED', 100)])
      .toEqual(['Source check', 'Source check', 'Chunking and embedding', 'Quality validation', undefined]);
    expect(view({ state: 'PROCESSING', awaiting_decision: false, progress: 45 })).toContain('<progress max="100" value="45"');
  });
});

describe('bulk archive and permanent delete', () => {
  const rows = Object.keys(STATE_LABELS).flatMap((state) => ['NEW', 'IRRELEVANT', 'DUPLICATE'].map((classification) =>
    update({ id: `${state}-${classification}`, ref: `${state}-${classification}`, state, classification, awaiting_decision: false })));

  it('offers a checkbox only on rows that can be archived, and never Delete outside the Archived view', () => {
    const html = render({ status: status(), updates: rows });
    expect([...html.matchAll(/type="checkbox"[^>]*aria-label="Select ([A-Z_]+-[A-Z]+)"/g)].map((m) => m[1]))
      .toEqual(rows.filter(canArchive).map((row) => row.ref));
    expect(html.match(/aria-label="Select all updates that can be archived"/g)).toHaveLength(1);
    expect(html).not.toContain('Selected (');
    expect(html).not.toContain('aria-label="Delete ');
  });

  it('shows no checkbox column when nothing in the view can be archived', () => {
    expect(render({ status: status(), updates: [update()] })).not.toContain('type="checkbox"');
  });

  it('names the action and the number of selected rows', () => {
    const toolbar = (over: Partial<Parameters<typeof SelectionToolbar>[0]>) => text(renderToStaticMarkup(
      <SelectionToolbar count={3} all={false} archived={false} busy={false} onRun={() => undefined} onClear={() => undefined} {...over} />));
    expect(toolbar({})).toContain('3 selected Archive Selected (3)');
    expect(toolbar({ archived: true })).toContain('Delete Selected (3)');
    expect(toolbar({ archived: true, all: true })).toContain('Delete All Selected Archived (3)');
  });

  it('warns before archiving failures and before deleting', () => {
    expect(bulkArchiveMessage([{ state: 'FAILED' }, { state: 'DISCOVERED' }])).toContain('1 of them failed: they can no longer be retried');
    expect(bulkArchiveMessage([{ state: 'DISCOVERED' }, { state: 'DISCOVERED' }])).not.toContain('retried');
    const message = text(renderToStaticMarkup(<DeleteMessage updates={Array.from({ length: 12 }, (_, i) => ({ ref: `U${i}` }))} />));
    expect(message).toContain('This permanently deletes the selected archived updates and cannot be undone.');
    expect(message).toContain('U9 and 2 more');
  });

  it('continues after a failure and reports both counts', async () => {
    const calls: string[] = [];
    const result = await forEachKnowledgeUpdate([{ ref: 'A' }, { ref: 'B' }, { ref: 'C' }], async ({ ref }) => {
      calls.push(ref);
      if (ref === 'B') throw new Error('ONLY_ARCHIVED_CAN_BE_DELETED');
    });
    expect(calls).toEqual(['A', 'B', 'C']);
    expect(bulkSummary('deleted', result)).toBe('2 of 3 updates deleted, 1 failed: B (Only archived updates can be deleted).');
    expect(bulkSummary('archived', { done: 3, failed: [] })).toBe('3 updates archived.');
  });
});

describe('failure and duplicate details', () => {
  const limits = { relevance_min: 0.15, probe_min_similarity: 0.3, probe_top_k: 10, max_displacement: 0.5, max_regression_drop: 0.1 };
  const failure = { stage: 'validation', code: 'VALIDATION_FAILED', failed_checks: ['retrieval_relevance', 'regression'],
    at: '2026-12-16T09:00:00Z', can_retry: true, message: 'Not published: quality checks failed.', exception_type: null };
  const check = (name: string, passed: boolean | null, value?: unknown) => ({ name, passed, mandatory: true, detail: value });

  it('shows every check, and what each failed one measured against its limit', () => {
    const html = view({ state: 'FAILED', awaiting_decision: false, failure, check_limits: limits, evaluation: { checks: [
      check('brim_relevance', true, 0.4),
      check('retrieval_relevance', false, [{ query: 'Q1', best_new_similarity: 0.46, kth_active_similarity: 0.6, in_top_k: false }]),
      check('regression', false, { questions: 8, displacement: 1, hit_rate_measured: false, hit_rate_drop: 0 })] } });
    const page = text(html);
    expect(page).toContain('Error message Not published: quality checks failed.');
    expect(page).toContain('Can be retried Yes');
    expect(page).toContain('✔ Passed SAP BRIM relevance');
    expect(page).toContain('&quot;Q1&quot;: not among the top results. Similarity: 46%. Required: 30%. Last listed result: 60%');
    expect(page).toContain('New content ranked first for 100% of 8 existing questions. Allowed: 50%');
    expect(page).not.toContain('Exception type');
    expect(html.match(/class="ki-checks"/g)).toHaveLength(1); // not repeated under "Quality checks"
  });

  it('names the exception, and lists checks that never ran as not run', () => {
    const checks = [check('chunks_indexed', true, 4), check('retrieval_relevance', false, 'could not run (EmbeddingTimeout)')];
    const page = text(view({ state: 'FAILED', awaiting_decision: false, evaluation: { checks }, check_limits: limits,
      failure: { ...failure, failed_checks: ['retrieval_relevance'], exception_type: 'EmbeddingTimeout', can_retry: false } }));
    expect(page).toContain('Exception type EmbeddingTimeout');
    expect(page).toContain('Could not run: EmbeddingTimeout');
    expect(page).toContain('– Not run Existing quality preserved');
    expect(page).toContain('Can be retried No: this revision has no recorded approval');
    expect(checksWithSkipped([check('chunks_indexed', true, 4)])).toHaveLength(1);
    expect(checkFindings(check('access_control', false, { groups: [] }), limits)).toEqual([]); // nothing is made up
    expect(checkFindings(check('retrieval_relevance', false, { unknown: 1 }), limits)).toEqual([]);
    expect(checkFindings(check('retrieval_relevance', false, []), limits)).toEqual(['No test question could be built from the update.']);
  });

  it('does not present the checks of an earlier attempt as the current failure', () => {
    const page = text(view({ state: 'FAILED', awaiting_decision: false, failure: { ...failure, code: 'NO_EMBED_PERMISSION', failed_checks: [] },
      evaluation: { checks: [check('chunks_indexed', true, 4)], validated_at: '2026-12-16T09:00:00' } }));
    expect(page).toContain('Validation summary of an earlier attempt (');
  });

  it('names what a duplicate matches, and claims nothing when that record is gone', () => {
    const duplicate = { content_fingerprint: 'a'.repeat(64), file_sha256: 'b'.repeat(64), documents: [],
      updates: [{ ref: 'BRIM-UPD-0123', title: 'Original', state: 'PUBLISHED', url: 'https://help.sap.com/o' }] };
    const html = view({ duplicate });
    const page = text(html);
    expect(page).toContain('Duplicate detected Duplicate of BRIM-UPD-0123: Original (Published)');
    expect(html).toContain('href="https://help.sap.com/o"');
    expect(page).toContain('a'.repeat(64));
    expect(page).not.toContain('b'.repeat(64)); // no document with that file was found
    expect(page).toContain('no confidence score is recorded');
    expect(text(view({ duplicate: { ...duplicate, updates: [] } }))).toContain('The record it matched no longer exists.');
    expect(view({ duplicate: { ...duplicate, updates: [{ ...duplicate.updates[0], url: 'javascript:alert(1)' }] } })).not.toContain('javascript:');
    expect(text(view())).not.toContain('Duplicate detected');
  });
});

describe('recommended source settings', () => {
  const recommended = { official_location: 'https://help.sap.com/cc', keywords: ['SAP CC', 'Convergent Charging'], usage_notes: 'Public help.',
    sync_interval_hours: 24, access_mechanism: 'auto_discovery', permissions: ['discover', 'collect', 'store', 'embed'] };

  it('pre-fills a source nobody configured, without authorizing, enabling or showing it in answers', () => {
    const fresh = source({ recommended, notes_are_placeholder: true });
    const { values } = recommendedValues(fresh);
    expect(values).toMatchObject({ official_location: 'https://help.sap.com/cc', keywords: 'SAP CC\nConvergent Charging',
      access_mechanism: 'auto_discovery', usage_notes: 'Public help.', may_embed: true });
    for (const key of ['authorization_status', 'enabled', 'may_redistribute']) expect(values).not.toHaveProperty(key);
    const html = renderToStaticMarkup(<SourceEditor source={fresh} onClose={() => undefined} onSaved={() => undefined} />);
    expect(html).toContain('value="https://help.sap.com/cc"');
    expect(text(html)).toContain('nothing is saved until you select Save');
    expect(html).not.toMatch(/id="ki-(loc|keywords|notes|interval)"[^>]*(disabled|readOnly)/i);
  });

  it('never replaces what an administrator saved, and leaves unknown sources alone', () => {
    const configured = source({ recommended, notes_are_placeholder: false, access_mechanism: 'auto_discovery', usage_notes: 'Ours',
      official_location: 'https://help.sap.com/docs/BRIM', config: { keywords: ['BRIM'] }, sync_interval_hours: 1 });
    expect(recommendedValues(configured)).toEqual({ values: {}, labels: [] });
    expect(recommendedValues(source({ recommended: null }))).toEqual({ values: {}, labels: [] });
  });
});

describe('knowledge text helpers', () => {
  it('maps states and freshness to tones', () => {
    expect(stateTone('PUBLISHED')).toBe('success');
    expect(stateTone('FAILED')).toBe('danger');
    expect(stateTone('QUARANTINED')).toBe('warn');
    expect(freshnessTone('not_authorized')).not.toBe('success');
  });

  it('reports unrun checks as not run rather than passed', () => {
    expect(checkResult(true)).toBe('Passed');
    expect(checkResult(false)).toBe('Failed');
    expect(checkResult(null)).toBe('Not run');
  });

  it('turns server codes into readable messages and keeps unknown text', () => {
    expect(codeMessage('REVISION_CHANGED')).not.toBe('REVISION_CHANGED');
    expect(codeMessage('Something else')).toBe('Something else');
  });
});

describe('document-specific retrieval evaluation', () => {
  const passage = (rank: number, isNew: boolean, grade: number) => ({ rank, chunk_id: `c${rank}${isNew ? 'n' : ''}`, document_id: 'd',
    title: isNew ? 'CI release note' : 'Published guide', is_new: isNew, grade, score: 0.03, dense: 0.5, lexical: 0.4, snippet: `Passage ${rank}` });
  const question = { id: 'd-tcode-1', kind: 'tcode', origin: 'document', text: 'What is transaction FKKINV_MA used for in Convergent Invoicing?',
    expected_terms: ['FKKINV_MA', 'invoicing run'], reference: 'Transaction FKKINV_MA starts a mass invoicing run.', source_chunk_id: 'c1n', anchor: 'FKKINV_MA' };
  const part = (before: number, after: number) => ({ questions: 1, composite: { before, after, delta: after - before },
    metrics: { ndcg: { before, after, delta: after - before }, grounding: { before: 0.5, after: 0.5, delta: 0 } } });
  const report = (over: Partial<KnowledgeRetrievalEvaluation> = {}): KnowledgeRetrievalEvaluation => ({
    version: 1, status: 'evaluated', document_id: 'd', prepared_at: '2026-12-22T09:00:00', evaluated_at: '2026-12-22T09:05:00',
    profile: { modules: ['CI'], tcodes: ['FKKINV_MA'], business_objects: ['billable item'], tables: [] },
    questions: [question], control_questions: [],
    metric_definitions: [{ name: 'ndcg', label: 'Ranking (nDCG@k)', dimension: 'ranking', description: '' },
      { name: 'grounding', label: 'Grounding', dimension: 'grounding', description: '' }],
    config: { top_k: 10, max_metric_drop: 0.02, metric_drop_overrides: { grounding: 0 }, min_composite_gain: 0, max_degraded_share: 0.25, min_new_content_hit_rate: 0.5 },
    results: [{ question_id: question.id, origin: 'document', delta: 0.4, degraded: false, new_content_rank: 1,
      baseline: { metrics: { ndcg: 0.2, grounding: 0.5 }, composite: 0.35, top: [passage(1, false, 0)] },
      candidate: { metrics: { ndcg: 0.9, grounding: 0.5 }, composite: 0.75, top: [passage(1, true, 1), passage(2, false, 0)] } }],
    summary: { document: part(0.2, 0.9), control: null, new_content_hit_rate: 1, degraded_questions: 0, degraded_share: 0, verdict: 'improved' },
    failures: [], passed: true, ...over,
  });

  it('shows the extracted profile, the metrics before and after, and every question with its results', () => {
    const page = text(view({ state: 'PUBLISHED', awaiting_decision: false, evaluation: {
      checks: [{ name: 'retrieval_evaluation', passed: true, mandatory: true }], retrieval_evaluation: report() } }));
    expect(page).toContain('✔ Passed Retrieval quality kept or improved (document-specific evaluation)');
    expect(page).toContain('Passed Improved 1 document questions. New document in the top 10 for 100% of its questions (required: 50%)');
    expect(page).toContain('Transactions (T-Codes) FKKINV_MA');
    expect(page).toContain('Business objects billable item');
    expect(page).not.toContain('Tables');  // empty profile fields are left out
    expect(page).toContain('Ranking (nDCG@k) 0.20 0.90 +0.70 0.02');
    expect(page).toContain('Grounding 0.50 0.50 ±0.00 0.00');  // per-metric override of the allowed drop
    expect(page).toContain('Composite 0.20 0.90 +0.70');
    expect(page).toContain('What is transaction FKKINV_MA used for in Convergent Invoicing? · 0.35 → 0.75 +0.40 · new document at rank 1');
    expect(page).toContain('Expected terms FKKINV_MA, invoicing run');
    expect(page).toContain('Before: published knowledge base');
    expect(page).toContain('New document CI release note relevance 1.00');
  });

  it('explains a failed evaluation with the recorded reasons', () => {
    const failures = [{ code: 'METRIC_REGRESSED', metric: 'ndcg', message: 'Ranking (nDCG@k) fell from 0.90 to 0.20 on the document\'s questions (allowed drop: 0.02).' }];
    const failed = report({ passed: false, failures, summary: { ...report().summary!, document: part(0.9, 0.2), verdict: 'regressed' } });
    const check = { name: 'retrieval_evaluation', passed: false, mandatory: true, detail: { failures } };
    const page = text(view({ state: 'FAILED', awaiting_decision: false, evaluation: { checks: [check], retrieval_evaluation: failed },
      failure: { stage: 'validation', code: 'VALIDATION_FAILED', failed_checks: ['retrieval_evaluation'], at: null, can_retry: true } }));
    expect(page).toContain('Failed checks Retrieval quality kept or improved (document-specific evaluation)');
    expect(page).toContain('Failed Regressed');
    expect(page).toContain('Why validation failed');
    expect(page.match(/Ranking \(nDCG@k\) fell from 0.90 to 0.20/g)).toHaveLength(2);  // under the check and in the evaluation
    expect(checkFindings({ name: 'retrieval_evaluation', passed: false, mandatory: true, detail: 'could not run (EmbeddingTimeout)' }))
      .toEqual(['Could not run: EmbeddingTimeout']);
  });

  it('shows the generated questions before validation has run them', () => {
    const prepared = report({ status: 'prepared', results: undefined, summary: undefined, failures: undefined, passed: undefined });
    const page = text(view({ state: 'VALIDATING', awaiting_decision: false, evaluation: { retrieval_evaluation: prepared } }));
    expect(page).toContain('1 questions were generated from this document after chunking');
    expect(page).toContain('What is transaction FKKINV_MA used for in Convergent Invoicing?');
    expect(page).not.toContain('Composite');
  });

  it('adds the new check as not run when validation stopped before it, and keeps old records as they were', () => {
    const check = (name: string, passed: boolean | null) => ({ name, passed, mandatory: true });
    expect(checksWithSkipped([check('chunks_indexed', false)]).map((c) => c.name)).toEqual(['chunks_indexed', 'retrieval_evaluation']);
    expect(checksWithSkipped([check('retrieval_relevance', false)]).map((c) => c.name)).toEqual(['retrieval_relevance', 'regression']);
    expect(signedDelta(-0.031)).toBe('-0.03');
    expect(deltaTone(-0.01, 0.02)).toBe('warn');
    expect(deltaTone(-0.05, 0.02)).toBe('danger');
  });
});

describe('staging lifecycle in the update detail', () => {
  it('shows where the document is: private staging, published, or removed with the record kept', () => {
    expect(text(view({ staging: { status: 'staging', document_id: 'd', chunks: 4, kb_state: 'staged' } })))
      .toContain('Knowledge base copy private staging (not in Documents, Ingestion or chat), 4 passages');
    expect(text(view({ staging: { status: 'production', document_id: 'd', chunks: 4, kb_state: 'active' } })))
      .toContain('published in the knowledge base, 4 passages');
    expect(text(view({ state: 'FAILED', awaiting_decision: false, staging: { status: 'removed', document_id: null, chunks: 0 } })))
      .toContain('staging removed; the record, evaluation and history are kept');
    expect(text(view({ staging: null }))).not.toContain('Knowledge base copy');
  });

  it('labels the duplicate-content check and the expert confirmation that restarts processing', () => {
    expect(CHECK_LABELS.not_in_production).toBe('Not already in the knowledge base');
    const page = text(view({ state: 'QUARANTINED', awaiting_decision: false,
      evaluation: { quarantine_reason: 'EXPERT_REVIEW_REQUIRED' } }));
    expect(page).toContain('SAP expert confirmed: process and validate again');
  });
});
