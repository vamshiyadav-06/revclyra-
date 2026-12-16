import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import type { KnowledgeSourceInfo, KnowledgeStatus, KnowledgeUpdateSummary, KnowledgeVersionInfo } from '../../services/api';
import { ADMIN_PAGE_ELEMENTS } from './adminRoutes';
import { AdminKnowledgePage, type KnowledgePageData } from './AdminKnowledgePage';
import { checkResult, codeMessage, freshnessTone, stateTone } from '../../components/admin/knowledge/knowledgeText';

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
