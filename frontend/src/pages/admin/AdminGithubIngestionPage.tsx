import { useCallback, useEffect, useState } from 'react';
import type { ChangeEvent, FormEvent } from 'react';
import { CheckCircle2, Pause, Play, RotateCcw, Square, Trash2, Upload } from 'lucide-react';
import {
  apiGhAddRepositories,
  apiGhJob,
  apiGhJobAction,
  apiGhJobs,
  apiGhLinks,
  apiGhLogs,
  apiGhOverview,
  apiGhRemoveRepository,
  apiGhResources,
  apiGhSaveSettings,
  apiGhStartJob,
  apiGhUpdateRepository,
  apiGhUploadRepositories,
  apiGhValidateRepositories,
} from '../../services/api';
import type {
  GhAddResult,
  GhCrawlSettings,
  GhJobProgress,
  GhJobSummary,
  GhLink,
  GhLogEntry,
  GhOverview,
  GhRepository,
  GhResource,
} from '../../services/api';
import { AdminCardHeader } from '../../components/admin/shell/AdminCardHeader';
import {
  ACCESS_BADGE,
  ACCESS_LABEL,
  JOB_ACTIVE,
  JOB_BADGE,
  formatBytes,
  formatWhen,
  jobMetrics,
  parseUrlList,
  skipLabel,
} from '../../components/admin/github/githubIngestionFormat';
import '../../components/organisation/organisation.css';

interface Props {
  /** Preloaded overview (tests); fetched when omitted. */
  initial?: GhOverview;
}

type Tab = 'links' | 'history' | 'logs' | 'resources';
const POLL_MS = 3000;

export function AdminGithubIngestionPage({ initial }: Props = {}) {
  const [overview, setOverview] = useState<GhOverview | null>(initial ?? null);
  const [job, setJob] = useState<GhJobProgress | null>(initial?.job ?? null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>('links');

  const load = useCallback(
    () =>
      apiGhOverview().then(
        (data) => {
          setOverview(data);
          setJob(data.job);
          setError(null);
        },
        (err: unknown) => setError(err instanceof Error ? err.message : 'Failed to load GitHub ingestion'),
      ),
    [],
  );

  useEffect(() => {
    if (initial) return;
    load();
  }, [initial, load]);

  // Live progress: poll the job while it is active (the job itself runs in the background on the server).
  const activeJobId = job && JOB_ACTIVE.has(job.status) ? job.id : null;
  useEffect(() => {
    if (!activeJobId || initial) return;
    const timer = window.setInterval(() => {
      apiGhJob(activeJobId).then(setJob, () => undefined);
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [activeJobId, initial]);

  const run = async (name: string, action: () => Promise<unknown>, success?: string) => {
    setBusy(name);
    setError(null);
    setNotice(null);
    try {
      await action();
      if (success) setNotice(success);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Request failed');
    } finally {
      setBusy(null);
    }
  };

  const describeAdd = (result: GhAddResult) =>
    `${result.added.length} added, ${result.existing.length} already configured` +
    (result.invalid.length ? `, ${result.invalid.length} rejected (${result.invalid.map((i) => i.url).join(', ')})` : '') +
    '. Nothing is read until you press Start ingestion.';

  const repositories = overview?.repositories ?? [];
  const configured = repositories.filter((r) => r.source !== 'linked');
  const linked = repositories.filter((r) => r.source === 'linked');
  const enabledCount = repositories.filter((r) => r.enabled).length;
  const isActive = Boolean(job && JOB_ACTIVE.has(job.status));

  return (
    <div className="adm-stack">
      <section className="adm-card" aria-labelledby="gh-title">
        <AdminCardHeader
          title="GitHub Knowledge Ingestion"
          titleId="gh-title"
          description="Configure GitHub repositories, then start ingestion: branches, folders, files and the documentation they link to are read recursively into the knowledge base the chatbot answers from."
        />
        {overview && !overview.token_configured && (
          <p className="adm-dl-hint gh-hint">
            No GITHUB_TOKEN is configured: public repositories only, and GitHub allows 60 API requests per hour (the crawler
            waits when the limit is reached). A read-only token raises this to 5,000.
          </p>
        )}
        {overview && !overview.enabled && (
          <p className="org-alert" role="alert">
            GitHub ingestion is disabled on this server (GITHUB_INGESTION_ENABLED).
          </p>
        )}
        {error && (
          <p className="org-alert" role="alert">
            {error}
          </p>
        )}
        {notice && (
          <p className="adm-dl-hint" role="status">
            {notice}
          </p>
        )}

        {!overview && !error ? (
          <div className="adm-skeleton-list" role="status" aria-label="Loading GitHub ingestion">
            <span className="adm-skeleton" />
            <span className="adm-skeleton" />
          </div>
        ) : overview ? (
          <>
            <AddRepositories busy={busy} onAdd={(urls) => run('add', () => apiGhAddRepositories(urls).then((r) => setNotice(describeAdd(r))))}
              onUpload={(file) => run('upload', () => apiGhUploadRepositories(file).then((r) => setNotice(describeAdd(r))))} />

            <RepositoryTable
              title={`Configured repositories (${configured.length})`}
              repositories={configured}
              busy={busy}
              locked={isActive}
              onValidate={() => run('validate', () => apiGhValidateRepositories())}
              onToggle={(repo) => run(`toggle-${repo.id}`, () => apiGhUpdateRepository(repo.id, { enabled: !repo.enabled }))}
              onMode={(repo, mode) => run(`mode-${repo.id}`, () => apiGhUpdateRepository(repo.id, { branch_mode: mode }))}
              onRemove={(repo) => {
                if (window.confirm(`Remove ${repo.full_name}? Knowledge already ingested from it stays in the knowledge base.`)) {
                  void run(`remove-${repo.id}`, () => apiGhRemoveRepository(repo.id));
                }
              }}
            />
            {linked.length > 0 && (
              <RepositoryTable
                title={`Linked repositories found while crawling (${linked.length})`}
                hint="Crawled because a configured repository links to them. Enable one to include it in every future run."
                repositories={linked}
                busy={busy}
                locked={isActive}
                onToggle={(repo) => run(`toggle-${repo.id}`, () => apiGhUpdateRepository(repo.id, { enabled: !repo.enabled }))}
                onMode={(repo, mode) => run(`mode-${repo.id}`, () => apiGhUpdateRepository(repo.id, { branch_mode: mode }))}
                onRemove={(repo) => void run(`remove-${repo.id}`, () => apiGhRemoveRepository(repo.id))}
              />
            )}

            <CrawlSettings settings={overview.settings} busy={busy} locked={isActive}
              onSave={(patch) => run('settings', () => apiGhSaveSettings(patch), 'Crawl settings saved.')} />
          </>
        ) : null}
      </section>

      {overview && (
        <section className="adm-card" aria-labelledby="gh-job-title">
          <AdminCardHeader
            title="Ingestion"
            titleId="gh-job-title"
            description="Processing runs in the background and continues if you close this page."
            actions={
              <JobControls job={job} busy={busy} enabledCount={enabledCount}
                onStart={(mode) => run('start', () => apiGhStartJob(mode), 'Ingestion started.')}
                onAction={(action) => job && run(action, () => apiGhJobAction(job.id, action))} />
            }
          />
          {job ? <JobProgress job={job} configured={configured.length} /> : <p className="adm-dl-hint">No ingestion has run yet.</p>}

          <div className="gh-tabs" role="tablist" aria-label="Ingestion details">
            {(
              [
                ['links', 'Discovered links'],
                ['history', 'Ingestion history'],
                ['logs', 'Logs'],
                ['resources', 'Ingested resources'],
              ] as [Tab, string][]
            ).map(([id, label]) => (
              <button key={id} type="button" role="tab" aria-selected={tab === id}
                className={`adm-btn adm-btn-sm${tab === id ? ' adm-btn-primary' : ''}`} onClick={() => setTab(id)}>
                {label}
              </button>
            ))}
          </div>
          {tab === 'links' && (job ? <LinksTable jobId={job.id} refreshKey={job.links_processed} /> : <p className="adm-dl-hint">Start an ingestion to see links.</p>)}
          {tab === 'history' && <History refreshKey={job?.status ?? ''} />}
          {tab === 'logs' && (job ? <Logs jobId={job.id} refreshKey={job.links_processed} /> : <p className="adm-dl-hint">No logs yet.</p>)}
          {tab === 'resources' && <Resources />}
        </section>
      )}
    </div>
  );
}

// ------------------------------------------------------------------------------------------- repositories

function AddRepositories({ busy, onAdd, onUpload }: { busy: string | null; onAdd: (urls: string[]) => void; onUpload: (file: File) => void }) {
  const [text, setText] = useState('');
  const urls = parseUrlList(text);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (urls.length) {
      onAdd(urls);
      setText('');
    }
  };
  const pick = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (file) onUpload(file);
    event.target.value = '';
  };
  return (
    <form className="adm-panel gh-add" onSubmit={submit} aria-label="Add repositories">
      <label htmlFor="gh-urls" className="adm-panel-title">
        Add repository URLs
      </label>
      <textarea id="gh-urls" className="gh-textarea" rows={3} value={text} onChange={(e) => setText(e.target.value)}
        placeholder={'https://github.com/SAP-samples/abap-cheat-sheets\nhttps://github.com/owner/repository'} />
      <div className="gh-row">
        <button type="submit" className="adm-btn adm-btn-primary adm-btn-sm" disabled={!urls.length || busy !== null}>
          Add {urls.length > 1 ? `${urls.length} URLs` : 'URL'}
        </button>
        <label className={`adm-btn adm-btn-sm${busy !== null ? ' is-disabled' : ''}`}>
          <Upload aria-hidden="true" /> Upload TXT or CSV
          <input type="file" accept=".txt,.csv,text/plain,text/csv" className="visually-hidden" onChange={pick} disabled={busy !== null} />
        </label>
        <span className="adm-dl-hint">Adding or uploading only saves the URLs.</span>
      </div>
    </form>
  );
}

interface RepositoryTableProps {
  title: string;
  hint?: string;
  repositories: GhRepository[];
  busy: string | null;
  locked: boolean;
  onValidate?: () => void;
  onToggle: (repo: GhRepository) => void;
  onMode: (repo: GhRepository, mode: GhRepository['branch_mode']) => void;
  onRemove: (repo: GhRepository) => void;
}

function RepositoryTable({ title, hint, repositories, busy, locked, onValidate, onToggle, onMode, onRemove }: RepositoryTableProps) {
  return (
    <div className="gh-block">
      <div className="gh-row gh-row-between">
        <h3 className="llm-subtitle">{title}</h3>
        {onValidate && repositories.length > 0 && (
          <button type="button" className="adm-btn adm-btn-sm" onClick={onValidate} disabled={busy !== null}>
            <CheckCircle2 aria-hidden="true" /> {busy === 'validate' ? 'Validating…' : 'Validate access'}
          </button>
        )}
      </div>
      {hint && <p className="adm-dl-hint">{hint}</p>}
      {repositories.length === 0 ? (
        <p className="adm-dl-hint">No repositories yet. Add GitHub URLs above.</p>
      ) : (
        <div className="org-table-wrap">
          <table className="org-table" aria-label={title}>
            <thead>
              <tr>
                <th scope="col">Repository</th>
                <th scope="col">Access</th>
                <th scope="col">Default branch</th>
                <th scope="col">Branches</th>
                <th scope="col">Last ingested</th>
                <th scope="col">Enabled</th>
                <th scope="col">
                  <span className="visually-hidden">Remove</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {repositories.map((repo) => (
                <tr key={repo.id} data-repo={repo.full_name}>
                  <td>
                    <a href={repo.url} target="_blank" rel="noreferrer noopener"><strong>{repo.full_name}</strong></a>
                    <small>
                      {repo.license ? `License ${repo.license}` : 'License unknown'}
                      {repo.is_private ? ' · private' : ''}
                      {repo.source === 'file' ? ' · from file' : ''}
                    </small>
                  </td>
                  <td><span className={ACCESS_BADGE[repo.access_status]}>{ACCESS_LABEL[repo.access_status]}</span></td>
                  <td>{repo.default_branch ?? '—'}</td>
                  <td>
                    <select aria-label={`Branches to crawl for ${repo.full_name}`} value={repo.branch_mode} disabled={busy !== null || locked}
                      onChange={(e) => onMode(repo, e.target.value as GhRepository['branch_mode'])}>
                      <option value="linked">Default + linked branches</option>
                      <option value="default">Default branch only</option>
                      <option value="all">All branches</option>
                    </select>
                  </td>
                  <td>{formatWhen(repo.last_ingested_at)}</td>
                  <td>
                    <input type="checkbox" aria-label={`Include ${repo.full_name}`} checked={repo.enabled}
                      disabled={busy !== null || locked} onChange={() => onToggle(repo)} />
                  </td>
                  <td>
                    <button type="button" className="org-icon-btn" aria-label={`Remove ${repo.full_name}`} title="Remove"
                      disabled={busy !== null || locked} onClick={() => onRemove(repo)}>
                      <Trash2 size={16} aria-hidden="true" />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------------------------------- settings

function CrawlSettings({ settings, busy, locked, onSave }: { settings: GhCrawlSettings; busy: string | null; locked: boolean;
  onSave: (patch: Partial<GhCrawlSettings>) => void }) {
  const [draft, setDraft] = useState<GhCrawlSettings>(settings);
  const number = (key: keyof GhCrawlSettings, label: string, hint?: string) => (
    <label className="gh-field">
      <span>{label}</span>
      <input type="number" value={Number(draft[key])} onChange={(e) => setDraft({ ...draft, [key]: Number(e.target.value) })} />
      {hint && <small>{hint}</small>}
    </label>
  );
  const toggle = (key: keyof GhCrawlSettings, label: string) => (
    <label className="gh-check">
      <input type="checkbox" checked={Boolean(draft[key])} onChange={(e) => setDraft({ ...draft, [key]: e.target.checked })} />
      {label}
    </label>
  );
  const blocked = draft.approved_external_domains
    .split(',')
    .map((d) => d.trim())
    .filter((d) => d && !settings.effective_external_domains.includes(d));
  return (
    <details className="adm-panel gh-settings">
      <summary className="adm-panel-title">Crawl scope and limits</summary>
      <div className="gh-grid">
        {number('max_depth', 'Maximum link depth', 'Levels of links followed from inside documents')}
        {number('max_urls_per_job', 'Maximum URLs per run')}
        {number('max_branches_per_repo', 'Maximum branches per repository')}
        {number('max_linked_repositories', 'Maximum linked repositories')}
        {number('max_external_depth', 'Maximum external link depth')}
        {number('request_delay_ms', 'Delay between requests (ms)')}
        <label className="gh-field">
          <span>Maximum file size (MB)</span>
          <input type="number" value={Math.round(draft.max_file_bytes / (1024 * 1024))}
            onChange={(e) => setDraft({ ...draft, max_file_bytes: Number(e.target.value) * 1024 * 1024 })} />
          <small>Now {formatBytes(settings.max_file_bytes)}</small>
        </label>
      </div>
      <div className="gh-row">
        {toggle('follow_linked_repositories', 'Follow links to other repositories')}
        {toggle('follow_external_links', 'Follow approved external documentation links')}
        {toggle('include_source_code', 'Include source code files (.abap, .py, …)')}
      </div>
      <label className="gh-field gh-field-wide">
        <span>Approved external domains (comma-separated)</span>
        <input type="text" value={draft.approved_external_domains}
          onChange={(e) => setDraft({ ...draft, approved_external_domains: e.target.value })} />
        <small>
          Followed now: {settings.effective_external_domains.join(', ') || 'none'}
          {blocked.length > 0 && ` · not permitted by the server's outbound allowlist: ${blocked.join(', ')}`}
        </small>
      </label>
      <button type="button" className="adm-btn adm-btn-primary adm-btn-sm" disabled={busy !== null || locked}
        onClick={() => {
          const { effective_external_domains: _ignored, ...patch } = draft;
          void _ignored;
          onSave(patch);
        }}>
        Save settings
      </button>
      {locked && <small className="adm-dl-hint"> Settings apply to the next run; the current run keeps its own copy.</small>}
    </details>
  );
}

// ------------------------------------------------------------------------------------------- job

function JobControls({ job, busy, enabledCount, onStart, onAction }: { job: GhJobProgress | null; busy: string | null; enabledCount: number;
  onStart: (mode: 'sync' | 'full') => void; onAction: (action: 'pause' | 'resume' | 'stop' | 'retry-failed') => void }) {
  const [mode, setMode] = useState<'sync' | 'full'>('sync');
  const active = Boolean(job && JOB_ACTIVE.has(job.status));
  return (
    <div className="gh-row">
      {!active && (
        <>
          <select aria-label="Ingestion mode" value={mode} onChange={(e) => setMode(e.target.value as 'sync' | 'full')} disabled={busy !== null}>
            <option value="sync">Changes only (skip unchanged files)</option>
            <option value="full">Re-ingest everything</option>
          </select>
          <button type="button" className="adm-btn adm-btn-primary" onClick={() => onStart(mode)} disabled={busy !== null || enabledCount === 0}>
            <Play aria-hidden="true" /> {busy === 'start' ? 'Starting…' : 'START INGESTION'}
          </button>
        </>
      )}
      {job?.status === 'running' && (
        <button type="button" className="adm-btn" onClick={() => onAction('pause')} disabled={busy !== null}>
          <Pause aria-hidden="true" /> PAUSE
        </button>
      )}
      {job?.status === 'paused' && (
        <button type="button" className="adm-btn" onClick={() => onAction('resume')} disabled={busy !== null}>
          <Play aria-hidden="true" /> RESUME
        </button>
      )}
      {active && (
        <button type="button" className="adm-btn" onClick={() => window.confirm('Stop this ingestion? Queued links are cancelled.') && onAction('stop')}
          disabled={busy !== null}>
          <Square aria-hidden="true" /> STOP
        </button>
      )}
      {job && job.failed > 0 && (
        <button type="button" className="adm-btn" onClick={() => onAction('retry-failed')} disabled={busy !== null}>
          <RotateCcw aria-hidden="true" /> RETRY FAILED LINKS ({job.failed})
        </button>
      )}
    </div>
  );
}

export function JobProgress({ job, configured }: { job: GhJobProgress; configured: number }) {
  const pct = Math.max(0, Math.min(100, job.progress_percent));
  return (
    <div className="gh-progress" aria-label="Ingestion progress">
      <div className="gh-row gh-row-between">
        <span>
          <span className={JOB_BADGE[job.status] ?? 'org-badge'}>{job.status}</span>{' '}
          <small className="adm-dl-hint">
            {job.mode === 'full' ? 'Full re-ingestion' : 'Changes only'} · started {formatWhen(job.started_at)}
            {job.finished_at ? ` · finished ${formatWhen(job.finished_at)}` : ''}
          </small>
        </span>
        <strong>{pct.toFixed(1)}%</strong>
      </div>
      <div className="gh-bar" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}
        aria-label={`${job.links_total - job.links_open} of ${job.links_total} known links finished`}>
        <span style={{ width: `${pct}%` }} />
      </div>
      <small className="adm-dl-hint">
        {(job.links_total - job.links_open).toLocaleString('en-US')} of {job.links_total.toLocaleString('en-US')} links known so far are
        finished; the total grows while new links are discovered.
        {job.limit_reached && ' The URL limit was reached: raise it in the crawl settings to go further.'}
        {job.api_blocked_until && job.status === 'running' && ` GitHub API limit reached; API requests wait until ${formatWhen(job.api_blocked_until)}.`}
      </small>
      {job.status === 'running' && job.current_url && (
        <dl className="adm-dl gh-current">
          <div><dt>Current URL</dt><dd className="gh-url">{job.current_url}</dd></div>
          <div><dt>Current repository</dt><dd>{job.current_repository ?? '—'}</dd></div>
          <div><dt>Current depth</dt><dd>{job.current_depth ?? '—'}</dd></div>
        </dl>
      )}
      <ul className="gh-metrics" aria-label="Ingestion metrics">
        {jobMetrics(job, configured).map(([label, value, hint]) => (
          <li key={label}>
            <span>{label}</span>
            <strong>{value}</strong>
            {hint && <small>{hint}</small>}
          </li>
        ))}
      </ul>
    </div>
  );
}

// ------------------------------------------------------------------------------------------- detail tabs

function LinksTable({ jobId, refreshKey }: { jobId: string; refreshKey: number }) {
  const [filter, setFilter] = useState({ status: '', kind: '', search: '' });
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<{ total: number; items: GhLink[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    apiGhLinks(jobId, { ...filter, offset, limit: 50 }).then(setData, (err: Error) => setError(err.message));
  }, [jobId, filter, offset, refreshKey]);
  return (
    <div className="gh-block">
      <div className="gh-row">
        <select aria-label="Link status" value={filter.status} onChange={(e) => { setOffset(0); setFilter({ ...filter, status: e.target.value }); }}>
          <option value="">All statuses</option>
          {['queued', 'processing', 'done', 'skipped', 'failed', 'cancelled'].map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <select aria-label="Link kind" value={filter.kind} onChange={(e) => { setOffset(0); setFilter({ ...filter, kind: e.target.value }); }}>
          <option value="">All kinds</option>
          {['repo', 'branch', 'blob', 'ghref', 'external', 'ignored'].map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <input type="search" aria-label="Search URLs" placeholder="Search URLs" value={filter.search}
          onChange={(e) => { setOffset(0); setFilter({ ...filter, search: e.target.value }); }} />
        {data && <small className="adm-dl-hint">{data.total.toLocaleString('en-US')} links</small>}
      </div>
      {error && <p className="org-alert" role="alert">{error}</p>}
      {data && (
        <div className="org-table-wrap">
          <table className="org-table" aria-label="Discovered links">
            <thead>
              <tr><th scope="col">URL</th><th scope="col">Kind</th><th scope="col">Status</th><th scope="col" className="num">Depth</th><th scope="col">Found in</th></tr>
            </thead>
            <tbody>
              {data.items.map((link) => (
                <tr key={link.id}>
                  <td className="gh-url"><a href={link.url} target="_blank" rel="noreferrer noopener">{link.url}</a></td>
                  <td>{link.kind}</td>
                  <td>
                    {link.status}
                    {(link.skip_reason || link.error) && <small>{link.error ?? skipLabel(link.skip_reason)}</small>}
                  </td>
                  <td className="num">{link.depth}</td>
                  <td className="gh-url"><small>{link.parent_url ?? 'configured repository'}</small></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data && data.total > 50 && (
        <div className="gh-row">
          <button type="button" className="adm-btn adm-btn-sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 50))}>Previous</button>
          <small className="adm-dl-hint">{offset + 1}–{Math.min(offset + 50, data.total)}</small>
          <button type="button" className="adm-btn adm-btn-sm" disabled={offset + 50 >= data.total} onClick={() => setOffset(offset + 50)}>Next</button>
        </div>
      )}
    </div>
  );
}

function History({ refreshKey }: { refreshKey: string }) {
  const [jobs, setJobs] = useState<GhJobSummary[] | null>(null);
  useEffect(() => {
    apiGhJobs().then((r) => setJobs(r.jobs), () => setJobs([]));
  }, [refreshKey]);
  if (!jobs) return <p className="adm-dl-hint">Loading…</p>;
  if (!jobs.length) return <p className="adm-dl-hint">No ingestion has run yet.</p>;
  return (
    <div className="org-table-wrap">
      <table className="org-table" aria-label="Ingestion history">
        <thead>
          <tr><th scope="col">Started</th><th scope="col">Status</th><th scope="col">Mode</th><th scope="col" className="num">Links</th>
            <th scope="col" className="num">Files extracted</th><th scope="col" className="num">Unchanged</th><th scope="col" className="num">Removed</th><th scope="col" className="num">Failed</th></tr>
        </thead>
        <tbody>
          {jobs.map((j) => (
            <tr key={j.id}>
              <td>{formatWhen(j.started_at)}</td>
              <td><span className={JOB_BADGE[j.status] ?? 'org-badge'}>{j.status}</span></td>
              <td>{j.mode}</td>
              <td className="num">{j.links_processed}</td>
              <td className="num">{j.files_extracted}</td>
              <td className="num">{j.files_unchanged}</td>
              <td className="num">{j.documents_removed}</td>
              <td className="num">{j.failed}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Logs({ jobId, refreshKey }: { jobId: string; refreshKey: number }) {
  const [logs, setLogs] = useState<GhLogEntry[] | null>(null);
  useEffect(() => {
    apiGhLogs(jobId).then((r) => setLogs(r.logs), () => setLogs([]));
  }, [jobId, refreshKey]);
  if (!logs) return <p className="adm-dl-hint">Loading…</p>;
  if (!logs.length) return <p className="adm-dl-hint">No log entries.</p>;
  return (
    <ul className="gh-logs" aria-label="Ingestion log">
      {logs.map((entry, index) => (
        <li key={`${entry.at}-${index}`} className={`gh-log-${entry.level}`}>
          <time>{formatWhen(entry.at)}</time> <strong>{entry.event}</strong> {entry.message}
        </li>
      ))}
    </ul>
  );
}

function Resources() {
  const [search, setSearch] = useState('');
  const [data, setData] = useState<{ total: number; items: GhResource[] } | null>(null);
  useEffect(() => {
    apiGhResources({ search, limit: 100 }).then(setData, () => setData({ total: 0, items: [] }));
  }, [search]);
  return (
    <div className="gh-block">
      <input type="search" aria-label="Search resources" placeholder="Search source URLs" value={search} onChange={(e) => setSearch(e.target.value)} />
      {data && (
        <div className="org-table-wrap">
          <table className="org-table" aria-label="Ingested resources">
            <thead>
              <tr><th scope="col">Source</th><th scope="col">Category</th><th scope="col">Status</th><th scope="col">Knowledge base</th><th scope="col">Commit</th></tr>
            </thead>
            <tbody>
              {data.items.map((r) => (
                <tr key={r.id}>
                  <td className="gh-url">
                    <a href={r.source_url} target="_blank" rel="noreferrer noopener">{r.title || r.source_url}</a>
                    <small>{r.repository ? `${r.repository}@${r.branch}` : r.source_url}{r.parent_url ? ` · from ${r.parent_url}` : ''}</small>
                  </td>
                  <td>{r.category ?? '—'}</td>
                  <td>{r.status}</td>
                  <td>{r.kb_status ?? '—'}</td>
                  <td>{r.commit_sha ? r.commit_sha.slice(0, 10) : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
