import { useEffect, useEffectEvent, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Loader2, Mail, Pause, Play, RefreshCw, Undo2, Upload } from 'lucide-react';
import {
  apiKnowledgeDecision,
  apiKnowledgeEmailHistory,
  apiKnowledgeMonitor,
  apiKnowledgeRollback,
  apiKnowledgeSaveSource,
  apiKnowledgeStatus,
  apiKnowledgeSyncAll,
  apiKnowledgeSyncSource,
  apiKnowledgeTestEmail,
  apiKnowledgeUpdate,
  apiKnowledgeUpdates,
  apiKnowledgeUpload,
  apiKnowledgeVersions,
  type EmailHistory,
  type KnowledgeSourceInfo,
  type KnowledgeStatus,
  type KnowledgeUpdateDetail,
  type KnowledgeUpdateSummary,
  type KnowledgeVersionInfo,
} from '../../services/api';
import { AdminCardHeader } from '../../components/admin/shell/AdminCardHeader';
import { AdminTile } from '../../components/admin/shell/AdminTile';
import { ConfirmDialog, OrgModal } from '../../components/organisation/OrgDialog';
import {
  CHECK_LABELS,
  FRESHNESS_LABELS,
  MECHANISM_LABELS,
  STATE_LABELS,
  checkResult,
  codeMessage,
  formatWhen,
  freshnessTone,
  stateTone,
  type Tone,
} from '../../components/admin/knowledge/knowledgeText';
import '../../components/admin/knowledge/knowledge.css';

const BADGE: Record<Tone, string> = {
  success: 'org-badge org-badge-active', warn: 'org-badge org-badge-warn', danger: 'org-badge org-badge-danger',
  brand: 'org-badge org-badge-brand', violet: 'org-badge', neutral: 'org-badge',
};
const FILTERS: { label: string; value: string }[] = [
  { label: 'All', value: '' },
  { label: 'Pending approval', value: 'PENDING_APPROVAL,ON_HOLD' },
  { label: 'In progress', value: 'APPROVED,PROCESSING,VALIDATING' },
  { label: 'Published', value: 'PUBLISHED' },
  { label: 'Failed', value: 'FAILED' },
  { label: 'Conflicts / expert review', value: 'QUARANTINED' },
  { label: 'Closed', value: 'REJECTED,EXPIRED,SUPERSEDED,ROLLED_BACK,DISCOVERED' },
];
const message = (err: unknown) => (err instanceof Error ? codeMessage(err.message) : 'The request failed.');

export interface KnowledgePageData {
  status?: KnowledgeStatus;
  updates?: KnowledgeUpdateSummary[];
  versions?: KnowledgeVersionInfo[];
  mail?: EmailHistory;
}

/** Knowledge Intelligence: monitoring, sources, update review and decisions, versions and rollback. Real values only;
 * `initial` pre-fills the first render (the page still loads from the server). */
export function AdminKnowledgePage({ initial }: { initial?: KnowledgePageData } = {}) {
  const [params, setParams] = useSearchParams();
  const selectedKey = params.get('update');
  const [status, setStatus] = useState<KnowledgeStatus | null>(initial?.status ?? null);
  const [updates, setUpdates] = useState<KnowledgeUpdateSummary[] | null>(initial?.updates ?? null);
  const [versions, setVersions] = useState<KnowledgeVersionInfo[] | null>(initial?.versions ?? null);
  const [mail, setMail] = useState<EmailHistory | null>(initial?.mail ?? null);
  const [filter, setFilter] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [editing, setEditing] = useState<KnowledgeSourceInfo | null>(null);
  const [rollbackOf, setRollbackOf] = useState<KnowledgeVersionInfo | null>(null);

  const fetchAll = (stateFilter: string) =>
    Promise.allSettled([apiKnowledgeStatus(), apiKnowledgeUpdates(stateFilter || undefined), apiKnowledgeVersions(),
      apiKnowledgeEmailHistory()]).then(([s, u, v, m]) => {
      if (s.status === 'fulfilled') setStatus(s.value);
      if (u.status === 'fulfilled') setUpdates(u.value);
      if (v.status === 'fulfilled') setVersions(v.value);
      if (m.status === 'fulfilled') setMail(m.value);
      const failed = [s, u, v, m].find((r) => r.status === 'rejected') as PromiseRejectedResult | undefined;
      setError(failed ? message(failed.reason) : null);
    });

  const load = useEffectEvent(() => void fetchAll(filter));
  useEffect(() => {
    load();
    const timer = window.setInterval(() => load(), 15_000); // progress of running updates
    return () => window.clearInterval(timer);
  }, []);

  const run = async (label: string, action: () => Promise<unknown>, done?: string) => {
    setBusy(label);
    setNotice(null);
    try {
      await action();
      if (done) setNotice(done);
      setError(null);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(null);
      void fetchAll(filter);
    }
  };

  const counts = status?.counts ?? {};
  const sum = (...keys: string[]) => (status ? keys.reduce((total, key) => total + (counts[key] ?? 0), 0) : null);

  return (
    <section className="adm-card" aria-labelledby="admin-knowledge-title">
      <AdminCardHeader
        title="Knowledge Intelligence"
        titleId="admin-knowledge-title"
        description="Approval-based updates of the knowledge base from authorized SAP sources. Nothing is fetched from a source that is not authorized, and nothing is published without approval and passing quality checks."
        actions={
          <>
            <button type="button" className="adm-btn" onClick={() => void fetchAll(filter)} disabled={busy !== null}>
              <RefreshCw size={16} aria-hidden="true" /> Refresh
            </button>
            <button type="button" className="adm-btn" disabled={busy !== null}
              onClick={() => void run('sync', apiKnowledgeSyncAll, 'Checks of all enabled sources were scheduled.')}>
              <RefreshCw size={16} aria-hidden="true" /> Sync now
            </button>
            {status?.monitor.paused ? (
              <button type="button" className="adm-btn" disabled={busy !== null}
                onClick={() => void run('resume', () => apiKnowledgeMonitor('resume'), 'Monitoring resumed.')}>
                <Play size={16} aria-hidden="true" /> Resume monitoring
              </button>
            ) : (
              <button type="button" className="adm-btn" disabled={busy !== null || !status}
                onClick={() => void run('pause', () => apiKnowledgeMonitor('pause'), 'Monitoring paused. Approved updates still finish.')}>
                <Pause size={16} aria-hidden="true" /> Pause monitoring
              </button>
            )}
            <button type="button" className="adm-btn" disabled={busy !== null || status?.email.provider === 'disabled'}
              onClick={() => void run('mail', apiKnowledgeTestEmail, 'Test email queued to your address.')}>
              <Mail size={16} aria-hidden="true" /> Send test email
            </button>
          </>
        }
      />

      {status && !status.enabled && (
        <p className="org-notice" role="status">
          Monitoring is switched off on this server (KI_ENABLED=False): no source is checked, no email is read and
          approved updates are not processed until it is enabled. RevClyra does not claim its SAP knowledge is current.
        </p>
      )}
      {notice && <p className="org-notice" role="status">{notice}</p>}
      {error && <p className="org-alert" role="alert">{error}</p>}

      <div className="adm-tiles">
        <AdminTile label="Pending approval" tone="warn" value={sum('PENDING_APPROVAL', 'ON_HOLD')} loading={!status} />
        <AdminTile label="In progress" tone="brand" value={sum('APPROVED', 'PROCESSING', 'VALIDATING')} loading={!status} />
        <AdminTile label="Published" tone="success" value={sum('PUBLISHED')} loading={!status} />
        <AdminTile label="Failed or in review" tone="danger" value={sum('FAILED', 'QUARANTINED')} loading={!status} />
        <AdminTile label="Knowledge version" tone="violet" value={status ? status.knowledge_version?.number ?? 0 : null}
          loading={!status} hint={status?.knowledge_version ? formatWhen(status.knowledge_version.created_at) : 'No update published yet'} />
      </div>

      {status && (
        <div className="ki-grid">
          <div className="ki-panel">
            <h3>Monitoring</h3>
            <dl className="ki-facts">
              <dt>Scheduler</dt>
              <dd>{!status.enabled ? 'Off' : status.monitor.paused ? 'Paused' : status.monitor.active ? 'Running' : 'Not running'}</dd>
              <dt>Last run</dt>
              <dd>{formatWhen(status.monitor.last_tick_at)}{status.monitor.last_tick_error ? ` (error: ${status.monitor.last_tick_error})` : ''}</dd>
              <dt>Next source check</dt>
              <dd>{formatWhen(status.monitor.next_source_check_at)}</dd>
              <dt>Chat answers running</dt>
              <dd>{status.resources.answers.active} of {status.resources.answers.limit} (validation waits while chat is busy)</dd>
            </dl>
          </div>
          <div className="ki-panel">
            <h3>Email</h3>
            <dl className="ki-facts">
              <dt>Connection</dt>
              <dd>{status.email.provider === 'disabled' ? 'Not connected (KI_EMAIL_PROVIDER=disabled)' :
                `${status.email.provider}${status.email.configured ? '' : ' (credentials missing)'} - ${status.email.status ?? 'not used yet'}`}</dd>
              <dt>Recipients</dt>
              <dd>{status.email.recipients} administrator address(es), {status.email.mode} mode
                {status.email.recipients_without_admin > 0 &&
                  `; ${status.email.recipients_without_admin} without an active admin account (their replies are refused)`}</dd>
              <dt>Reply approvals</dt>
              <dd>{!status.email.reply_authentication_configured
                ? 'Refused until KI_EMAIL_TRUSTED_AUTHSERV_ID is set; use this page to decide'
                : status.email.sender_is_recipient
                  ? 'Refused: KI_EMAIL_FROM is also an approver address, and a reply to your own mailbox carries no '
                    + 'sender authentication; use a separate sender mailbox'
                  : 'Enabled (sender authentication configured)'}</dd>
              <dt>Queue</dt>
              <dd>{status.email.queued} waiting, {status.email.undeliverable} undeliverable</dd>
            </dl>
          </div>
        </div>
      )}

      <UpdatesSection updates={updates} filter={filter} selectedKey={selectedKey}
        onFilter={(value) => { setFilter(value); void fetchAll(value); }}
        onSelect={(key) => setParams(key ? { update: key } : {})}
        onChanged={() => void fetchAll(filter)} />

      <h3 className="ki-section-title">Sources and knowledge freshness</h3>
      <div className="org-table-wrap">
        <table className="org-table">
          <thead>
            <tr>
              <th scope="col">Source</th>
              <th scope="col">Access</th>
              <th scope="col">Authorization</th>
              <th scope="col">Freshness</th>
              <th scope="col">Last successful check</th>
              <th scope="col">Next check</th>
              <th scope="col"><span className="visually-hidden">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            {(status?.sources ?? []).map((source) => (
              <tr key={source.id}>
                <td><strong>{source.name}</strong><div className="ki-muted">{source.product_category}</div></td>
                <td>{MECHANISM_LABELS[source.access_mechanism] ?? source.access_mechanism}{source.enabled ? '' : ' (disabled)'}</td>
                <td><span className={BADGE[source.authorization_status === 'authorized' ? 'success' : 'neutral']}>{source.authorization_status}</span></td>
                <td>
                  <span className={BADGE[freshnessTone(source.freshness)]}>{FRESHNESS_LABELS[source.freshness] ?? source.freshness}</span>
                  {source.consecutive_failures > 0 && <div className="ki-muted">{source.consecutive_failures} failed check(s)</div>}
                </td>
                <td>{formatWhen(source.last_success_at)}</td>
                <td>{source.enabled ? formatWhen(source.next_check_at) : '—'}</td>
                <td className="ki-actions">
                  <button type="button" className="adm-btn adm-btn-sm" onClick={() => setEditing(source)}>Manage</button>
                  {source.access_mechanism === 'http_document' && source.enabled && (
                    <button type="button" className="adm-btn adm-btn-sm" disabled={busy !== null}
                      onClick={() => void run(`sync-${source.id}`, () => apiKnowledgeSyncSource(source.id), `${source.name} checked.`)}>
                      Sync
                    </button>
                  )}
                  {source.access_mechanism === 'admin_upload' && source.authorization_status === 'authorized' && source.permissions.discover && (
                    <UploadButton source={source} disabled={busy !== null}
                      onUpload={(file, release) => run(`upload-${source.id}`, () => apiKnowledgeUpload(source.id, file, release),
                        `${file.name} received; review it under Pending approval.`)} />
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h3 className="ki-section-title">Knowledge versions</h3>
      <div className="org-table-wrap">
        <table className="org-table">
          <thead>
            <tr>
              <th scope="col">Version</th>
              <th scope="col">Change</th>
              <th scope="col">Modules</th>
              <th scope="col" className="num">Passages added</th>
              <th scope="col" className="num">Passages retired</th>
              <th scope="col">When</th>
              <th scope="col"><span className="visually-hidden">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            {versions?.length === 0 && (
              <tr><td colSpan={7} className="ki-muted">No knowledge update has been published yet.</td></tr>
            )}
            {(versions ?? []).map((version) => (
              <tr key={version.id}>
                <td>{version.number}</td>
                <td>{version.kind === 'publish' ? `Published ${version.update_ref ?? ''}` : `Rollback of ${version.update_ref ?? ''}`}
                  {version.rolled_back_at && <div className="ki-muted">rolled back {formatWhen(version.rolled_back_at)}</div>}</td>
                <td>{version.sap_modules.join(', ') || '—'}</td>
                <td className="num">{version.chunks_added}</td>
                <td className="num">{version.chunks_retired}</td>
                <td>{formatWhen(version.created_at)}</td>
                <td>
                  {version.can_roll_back && (
                    <button type="button" className="adm-btn adm-btn-sm" onClick={() => setRollbackOf(version)}>
                      <Undo2 size={14} aria-hidden="true" /> Roll back
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h3 className="ki-section-title">Email activity</h3>
      <div className="ki-grid">
        <div className="org-table-wrap">
          <table className="org-table">
            <caption className="ki-caption">Sent</caption>
            <thead><tr><th scope="col">Email</th><th scope="col">To</th><th scope="col">Status</th></tr></thead>
            <tbody>
              {mail?.outbox.length === 0 && <tr><td colSpan={3} className="ki-muted">No email yet.</td></tr>}
              {(mail?.outbox ?? []).slice(0, 15).map((row) => (
                <tr key={row.id}>
                  <td>{row.subject}<div className="ki-muted">{formatWhen(row.created_at)}</div></td>
                  <td>{row.recipient}</td>
                  <td>{row.status}{row.last_error_code ? ` (${row.last_error_code}, ${row.attempts} attempts)` : ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="org-table-wrap">
          <table className="org-table">
            <caption className="ki-caption">Replies received</caption>
            <thead><tr><th scope="col">From</th><th scope="col">Command</th><th scope="col">Result</th></tr></thead>
            <tbody>
              {mail?.inbound.length === 0 && <tr><td colSpan={3} className="ki-muted">No replies yet.</td></tr>}
              {(mail?.inbound ?? []).slice(0, 15).map((row) => (
                <tr key={row.id}>
                  <td>{row.sender ?? '—'}<div className="ki-muted">{formatWhen(row.received_at)}</div></td>
                  <td>{row.command ?? '—'} {row.update_ref ?? ''}</td>
                  <td>{row.outcome}{row.reason ? ` (${codeMessage(row.reason)})` : ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {editing && (
        <SourceEditor source={editing} onClose={() => setEditing(null)}
          onSaved={(name) => { setEditing(null); setNotice(`${name} saved.`); void fetchAll(filter); }} />
      )}
      {rollbackOf && (
        <ConfirmDialog
          title={`Roll back knowledge version ${rollbackOf.number}?`}
          message={`The passages of ${rollbackOf.update_ref ?? 'this update'} leave retrieval at once, and the revision it replaced (if any) becomes active again. Nothing is deleted; the rollback is recorded as a new version.`}
          confirmLabel="Roll back"
          busy={busy === 'rollback'}
          onCancel={() => setRollbackOf(null)}
          onConfirm={() => void run('rollback', () => apiKnowledgeRollback(rollbackOf.id), `Version ${rollbackOf.number} rolled back.`)
            .then(() => setRollbackOf(null))}
        />
      )}
    </section>
  );
}

function UploadButton({ source, disabled, onUpload }: {
  source: KnowledgeSourceInfo; disabled: boolean; onUpload: (file: File, release?: string) => Promise<unknown>;
}) {
  const id = `ki-upload-${source.id}`;
  return (
    <label htmlFor={id} className={`adm-btn adm-btn-sm${disabled ? ' is-disabled' : ''}`}>
      <Upload size={14} aria-hidden="true" /> Upload
      <input id={id} type="file" className="visually-hidden" disabled={disabled}
        accept=".pdf,.docx,.txt,.md,.markdown,.csv"
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (!file) return;
          const release = window.prompt('SAP release stated by the document (leave empty if it does not state one):') ?? '';
          void onUpload(file, release.trim() || undefined);
        }} />
    </label>
  );
}

function UpdatesSection({ updates, filter, selectedKey, onFilter, onSelect, onChanged }: {
  updates: KnowledgeUpdateSummary[] | null; filter: string; selectedKey: string | null;
  onFilter: (value: string) => void; onSelect: (key: string | null) => void; onChanged: () => void;
}) {
  return (
    <>
      <div className="org-toolbar adm-toolbar ki-toolbar">
        <h3 className="ki-section-title">Updates</h3>
        <label htmlFor="ki-filter" className="visually-hidden">Filter updates by state</label>
        <select id="ki-filter" className="org-select org-select-sm" value={filter} onChange={(e) => onFilter(e.target.value)}>
          {FILTERS.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
        </select>
      </div>
      <div className="org-table-wrap">
        <table className="org-table">
          <thead>
            <tr>
              <th scope="col">Update</th>
              <th scope="col">Product / modules</th>
              <th scope="col">Release</th>
              <th scope="col">Classification</th>
              <th scope="col">State</th>
              <th scope="col">Detected</th>
            </tr>
          </thead>
          <tbody>
            {updates === null && <tr><td colSpan={6} className="ki-muted">Loading…</td></tr>}
            {updates?.length === 0 && <tr><td colSpan={6} className="ki-muted">No updates in this view.</td></tr>}
            {(updates ?? []).map((u) => (
              <tr key={u.id} className={selectedKey === u.ref || selectedKey === u.id ? 'is-selected' : undefined}>
                <td>
                  <button type="button" className="adm-link-btn" onClick={() => onSelect(u.ref)}>{u.ref}</button>
                  <div className="ki-muted">{u.title}</div>
                </td>
                <td>{u.sap_product ?? '—'}<div className="ki-muted">{u.sap_modules.join(', ')}</div></td>
                <td>{u.sap_release ?? 'not stated'}</td>
                <td>{u.classification}</td>
                <td>
                  <span className={BADGE[stateTone(u.state)]}>{STATE_LABELS[u.state] ?? u.state}</span>
                  {(u.state === 'PROCESSING' || u.state === 'VALIDATING') && <div className="ki-muted">{u.progress}%</div>}
                </td>
                <td>{formatWhen(u.detected_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {selectedKey && <UpdateDetail key={selectedKey} updateKey={selectedKey} onClose={() => onSelect(null)} onChanged={onChanged} />}
    </>
  );
}

function UpdateDetail({ updateKey, onClose, onChanged }: { updateKey: string; onClose: () => void; onChanged: () => void }) {
  const [detail, setDetail] = useState<KnowledgeUpdateDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const fetchDetail = () => apiKnowledgeUpdate(updateKey).then(setDetail, (err: unknown) => setError(message(err)));
  const load = useEffectEvent(() => void fetchDetail());
  useEffect(() => {
    load();
  }, [updateKey]);

  const decide = async (decision: string) => {
    if (!detail) return;
    setBusy(decision);
    setError(null);
    try {
      await apiKnowledgeDecision(detail.id, decision, detail.fingerprint);
      await fetchDetail();
      onChanged();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(null);
    }
  };

  const state = detail?.state;
  const actions: { decision: string; label: string; primary?: boolean; danger?: boolean }[] = [];
  if (state === 'PENDING_APPROVAL' || state === 'ON_HOLD') actions.push({ decision: 'approve', label: 'Approve & update', primary: true });
  if (state === 'PENDING_APPROVAL') actions.push({ decision: 'hold', label: 'Hold' });
  if (state === 'ON_HOLD') actions.push({ decision: 'resume', label: 'Back to pending' });
  if (state === 'QUARANTINED' && detail?.evaluation.quarantine_reason === 'EXPERT_REVIEW_REQUIRED') {
    actions.push({ decision: 'expert_confirm', label: 'SAP expert confirmed: validate again', primary: true });
  }
  if (state === 'FAILED') actions.push({ decision: 'retry', label: 'Retry', primary: true });
  if (state && ['PENDING_APPROVAL', 'ON_HOLD', 'FAILED', 'QUARANTINED'].includes(state)) actions.push({ decision: 'reject', label: 'Reject', danger: true });

  return (
    <OrgModal title={detail ? `${detail.ref}: ${detail.title}` : 'Update'} onClose={onClose} wide>
      {!detail && !error && <p className="ki-muted" role="status"><Loader2 size={14} className="animate-spin" aria-hidden="true" /> Loading…</p>}
      {error && <p className="org-alert" role="alert">{error}</p>}
      {detail && (
        <>
          <p><span className={BADGE[stateTone(detail.state)]}>{STATE_LABELS[detail.state] ?? detail.state}</span>
            {detail.error_code && <span className="ki-muted"> {codeMessage(detail.error_code)}</span>}</p>
          <dl className="ki-facts">
            <dt>Source</dt><dd>{detail.source?.name ?? '—'}</dd>
            <dt>Official publication date</dt><dd>{detail.published_at ? formatWhen(detail.published_at) : 'not stated by the source'}</dd>
            <dt>Detected by RevClyra</dt><dd>{formatWhen(detail.detected_at)}</dd>
            <dt>Approval expires</dt><dd>{formatWhen(detail.expires_at)}</dd>
            <dt>Relevance to SAP BRIM</dt><dd>{Math.round(detail.relevance * 100)}%</dd>
            {detail.canonical_url && (<><dt>Location</dt><dd className="ki-break">{detail.canonical_url}</dd></>)}
            {detail.approved_via && (<><dt>Approved</dt><dd>{formatWhen(detail.approved_at)} via {detail.approved_via}</dd></>)}
          </dl>
          <h4>Summary</h4>
          <pre className="ki-summary">{detail.summary}</pre>
          {(detail.analysis.conflicts ?? []).length > 0 && (
            <>
              <h4>Conflicts with verified knowledge</h4>
              <ul>{(detail.analysis.conflicts ?? []).map((c, i) => <li key={i}><strong>{c.identifier}</strong>: {c.claim}</li>)}</ul>
            </>
          )}
          {(detail.evaluation.checks ?? []).length > 0 && (
            <>
              <h4>Quality checks</h4>
              <ul className="ki-checks">
                {(detail.evaluation.checks ?? []).map((check) => (
                  <li key={check.name}>
                    <span className={BADGE[check.passed === true ? 'success' : check.passed === false ? 'danger' : 'neutral']}>
                      {checkResult(check.passed)}</span> {CHECK_LABELS[check.name] ?? check.name}{check.mandatory ? '' : ' (informational)'}
                  </li>
                ))}
              </ul>
            </>
          )}
          <h4>History</h4>
          <ol className="ki-events">
            {detail.events.map((event, i) => (
              <li key={i}>{formatWhen(event.at)}: {event.from ? `${STATE_LABELS[event.from] ?? event.from} → ` : ''}
                {STATE_LABELS[event.to] ?? event.to} ({event.channel})</li>
            ))}
          </ol>
          {actions.length > 0 && (
            <div className="org-modal-actions">
              {actions.map((a) => (
                <button key={a.decision} type="button" disabled={busy !== null} onClick={() => void decide(a.decision)}
                  className={`org-btn ${a.primary ? 'org-btn-primary' : a.danger ? 'org-btn-danger' : 'org-btn-ghost'}`}>
                  {busy === a.decision && <Loader2 size={14} className="animate-spin" aria-hidden="true" />}
                  {a.label}
                </button>
              ))}
            </div>
          )}
        </>
      )}
    </OrgModal>
  );
}

const PERMISSIONS: { key: 'discover' | 'collect' | 'store' | 'embed' | 'redistribute'; label: string }[] = [
  { key: 'discover', label: 'Discover changes' },
  { key: 'collect', label: 'Collect (download) content' },
  { key: 'store', label: 'Store content' },
  { key: 'embed', label: 'Embed into the knowledge base' },
  { key: 'redistribute', label: 'Show in answers to regular users' },
];

function SourceEditor({ source, onClose, onSaved }: { source: KnowledgeSourceInfo; onClose: () => void; onSaved: (name: string) => void }) {
  const [form, setForm] = useState({
    access_mechanism: source.access_mechanism,
    authorization_status: source.authorization_status,
    official_location: source.official_location ?? '',
    usage_notes: source.usage_notes ?? '',
    urls: (source.config.urls ?? []).join('\n'),
    sender_addresses: (source.config.sender_addresses ?? []).join('\n'),
    sync_interval_hours: source.sync_interval_hours,
    enabled: source.enabled,
    ...Object.fromEntries(PERMISSIONS.map((p) => [`may_${p.key}`, source.permissions[p.key]])),
  } as Record<string, string | number | boolean>);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const set = (key: string, value: string | number | boolean) => setForm((current) => ({ ...current, [key]: value }));
  const lines = (value: string | number | boolean) => String(value).split('\n').map((v) => v.trim()).filter(Boolean);

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await apiKnowledgeSaveSource(source.id, { ...form, urls: lines(form.urls), sender_addresses: lines(form.sender_addresses) });
      onSaved(source.name);
    } catch (err) {
      setError(message(err));
      setSaving(false);
    }
  };

  return (
    <OrgModal title={`Manage source: ${source.name}`} onClose={onClose} wide
      description="Grant only the permissions your organisation's agreement with SAP covers. Discovery, collection, storage, embedding and redistribution are separate; RevClyra never trains models on any source.">
      <div className="org-form">
        <div className="org-field">
          <label htmlFor="ki-mech">Access mechanism</label>
          <select id="ki-mech" className="org-select" value={String(form.access_mechanism)} onChange={(e) => set('access_mechanism', e.target.value)}>
            {Object.entries(MECHANISM_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </div>
        <div className="org-field">
          <label htmlFor="ki-auth">Authorization</label>
          <select id="ki-auth" className="org-select" value={String(form.authorization_status)} onChange={(e) => set('authorization_status', e.target.value)}>
            <option value="unauthorized">Not authorized</option>
            <option value="authorized">Authorized</option>
            <option value="revoked">Revoked</option>
          </select>
        </div>
        <fieldset className="ki-perms">
          <legend>Permissions</legend>
          {PERMISSIONS.map((p) => (
            <label key={p.key}>
              <input type="checkbox" checked={Boolean(form[`may_${p.key}`])} onChange={(e) => set(`may_${p.key}`, e.target.checked)} /> {p.label}
            </label>
          ))}
        </fieldset>
        <div className="org-field">
          <label htmlFor="ki-loc">Official location (https)</label>
          <input id="ki-loc" className="org-input" value={String(form.official_location)} onChange={(e) => set('official_location', e.target.value)} />
        </div>
        {form.access_mechanism === 'http_document' && (
          <div className="org-field">
            <label htmlFor="ki-urls">Official documents to check (one https URL per line, approved SAP domains only)</label>
            <textarea id="ki-urls" className="org-textarea" rows={4} value={String(form.urls)} onChange={(e) => set('urls', e.target.value)} />
          </div>
        )}
        {form.access_mechanism === 'email_subscription' && (
          <div className="org-field">
            <label htmlFor="ki-senders">Official sender addresses (one per line)</label>
            <textarea id="ki-senders" className="org-textarea" rows={3} value={String(form.sender_addresses)} onChange={(e) => set('sender_addresses', e.target.value)} />
          </div>
        )}
        <div className="org-field">
          <label htmlFor="ki-interval">Check every (hours, 1-168)</label>
          <input id="ki-interval" type="number" min={1} max={168} className="org-input" value={Number(form.sync_interval_hours)}
            onChange={(e) => set('sync_interval_hours', Number(e.target.value))} />
        </div>
        <div className="org-field">
          <label htmlFor="ki-notes">Permitted usage and agreement notes</label>
          <textarea id="ki-notes" className="org-textarea" rows={3} value={String(form.usage_notes)} onChange={(e) => set('usage_notes', e.target.value)} />
        </div>
        <label className="ki-check">
          <input type="checkbox" checked={Boolean(form.enabled)} onChange={(e) => set('enabled', e.target.checked)} /> Enabled
        </label>
        {error && <p className="org-alert" role="alert">{error}</p>}
        <div className="org-modal-actions">
          <button type="button" className="org-btn org-btn-ghost" onClick={onClose} disabled={saving}>Cancel</button>
          <button type="button" className="org-btn org-btn-primary" onClick={() => void save()} disabled={saving}>
            {saving && <Loader2 size={14} className="animate-spin" aria-hidden="true" />} Save
          </button>
        </div>
      </div>
    </OrgModal>
  );
}
