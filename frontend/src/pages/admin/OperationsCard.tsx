import { useCallback, useEffect, useRef, useState } from 'react';
import { Activity, AlertTriangle, CheckCircle2, ClipboardCheck, RefreshCw, Server } from 'lucide-react';
import { apiGetOperations } from '../../services/api';
import type {
  EvaluationRegression,
  OperationsAlert,
  OperationsEvaluation,
  OperationsSnapshot,
  ProviderHealth,
} from '../../services/api';
import { AdminCardHeader } from '../../components/admin/shell/AdminCardHeader';
import { AdminTile } from '../../components/admin/shell/AdminTile';
import type { AdminTileTone } from '../../components/admin/shell/AdminTile';
import { useRefreshSpinner } from '../../components/ui/useRefreshSpinner';

/** How often the card reloads while it is on screen. */
const REFRESH_MS = 30_000;

type TileKey = 'questions' | 'retrieval' | 'providers' | 'ingestion' | 'degraded' | 'resources';

/**
 * The tile each alert concerns (backend/app/observability/operations.py, ALERT_CHECKS). Server errors have no
 * tile of their own: they appear in the alert list and under Recent errors. The evaluation checks
 * (RevClyraEvalRegression, RevClyraEvalStale) concern the weekly run, not the live figures: they colour no tile.
 */
const ALERT_TILE: Record<string, TileKey> = {
  RevClyraUnavailableAnswersHigh: 'questions',
  RevClyraFailedAnswersHigh: 'questions',
  RevClyraRetrievalSlow: 'retrieval',
  RevClyraAllLLMProvidersFailing: 'providers',
  RevClyraLLMProviderFailing: 'providers',
  RevClyraIngestionStuck: 'ingestion',
  RevClyraIngestionBacklogOld: 'ingestion',
  RevClyraDegradedAnswersHigh: 'degraded',
  RevClyraQueryEmbeddingTimeouts: 'degraded',
  RevClyraMemoryHigh: 'resources',
};

/** Tasks the ingestion tile counts: waiting to start, being processed, or waiting to be retried. */
const ACTIVE_TASK_STATUSES = ['queued', 'running', 'retry_wait'];

function tileTone(alerts: OperationsAlert[], tile: TileKey): AdminTileTone {
  const concerned = alerts.filter((alert) => ALERT_TILE[alert.name] === tile);
  if (concerned.some((alert) => alert.severity === 'critical')) return 'danger';
  return concerned.length > 0 ? 'warn' : 'neutral';
}

const count = (n: number, one: string, many: string) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

function formatMs(ms: number): string {
  const rounded = Math.round(ms);
  return rounded < 1000 ? `${rounded} ms` : `${(ms / 1000).toFixed(1)} s`;
}

function formatShare(share: number): string {
  return `${(share * 100).toFixed(share > 0 && share < 0.1 ? 1 : 0)}%`;
}

function formatBytes(bytes: number): string {
  const gigabytes = bytes / 1024 ** 3;
  return gigabytes >= 1 ? `${gigabytes.toFixed(1)} GB` : `${Math.round(bytes / 1024 ** 2)} MB`;
}

function formatDuration(seconds: number): string {
  if (seconds < 59.5) return `${Math.round(seconds)} s`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const rest = minutes % 60;
  return rest ? `${Math.floor(minutes / 60)} h ${rest} min` : `${minutes / 60} h`;
}

/** HH:MM:SS in the viewer's time zone, or the value itself when it is not a date. */
function clock(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

/** YYYY-MM-DD HH:MM in the viewer's time zone, or the value itself when it is not a date. */
function dateTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

const shareOrNa = (share: number | null) => (share != null ? formatShare(share) : 'n/a');
const countOrNa = (n: number | null) => (n != null ? n.toLocaleString() : 'n/a');

/** The evaluation metrics brim_eval compares with the accepted run, as the panel names them. */
const REGRESSION_LABELS: Record<string, string> = {
  unsupported_claim_rate: 'Unsupported claims',
  citation_correctness: 'Citation correctness',
  recall_at_10: 'Recall@10',
  required_fact_coverage: 'Required facts covered',
  unsupported_question_pass_rate: 'Unsupported questions handled',
  tcode_false_rejections: 'Correct T-codes removed',
  tcode_false_acceptances: 'Wrong T-codes kept',
};

function regressionLine({ metric, accepted, latest }: EvaluationRegression): string {
  const show = metric.startsWith('tcode_') ? countOrNa : shareOrNa; // counts, or shares of 0-1
  return `${REGRESSION_LABELS[metric] ?? metric} ${show(accepted)} → ${show(latest)}`;
}

function reviewState(evaluation: Extract<OperationsEvaluation, { available: true }>): string {
  if (!evaluation.provisional) return 'Expert-reviewed';
  const { reviewed_rows: reviewed, dataset_rows: rows } = evaluation;
  return reviewed != null && rows != null
    ? `Provisional (${reviewed.toLocaleString()} of ${rows.toLocaleString()} reviewed)`
    : 'Provisional';
}

/** Names the providers that failed or are cooling down; the healthy ones are not listed. */
function providerHint(providers: ProviderHealth[]): string {
  if (providers.length === 0) return 'No provider is configured';
  const troubled = providers.flatMap((provider) => {
    const states = [
      provider.failures_15m > 0 ? `${provider.failures_15m.toLocaleString()} failed` : '',
      provider.paused ? 'paused' : '',
    ].filter(Boolean);
    return states.length > 0 ? [`${provider.provider} ${states.join(', ')}`] : [];
  });
  if (troubled.length > 0) return troubled.join(' · ');
  return providers.some((provider) => provider.calls_15m > 0) ? 'All answering' : 'No calls in 15 minutes';
}

function providerLine(provider: ProviderHealth): string {
  if (provider.calls_15m === 0) return 'No calls';
  const share = provider.failure_share_15m != null ? ` (${formatShare(provider.failure_share_15m)})` : '';
  return [
    count(provider.calls_15m, 'call', 'calls'),
    `${provider.failures_15m.toLocaleString()} failed${share}`,
    provider.p95_ms != null ? `p95 ${formatMs(provider.p95_ms)}` : 'p95 n/a',
    provider.last_error,
  ]
    .filter(Boolean)
    .join(' · ');
}

function ingestionTasks(tasks: Record<string, number> | null): number | null {
  return tasks ? ACTIVE_TASK_STATUSES.reduce((sum, status) => sum + (tasks[status] ?? 0), 0) : null;
}

function ingestionHint(ingestion: OperationsSnapshot['ingestion']): string {
  if (!ingestion.available) return 'The queue could not be read';
  const parts = [count(ingestion.live_workers ?? 0, 'live worker', 'live workers')];
  if (ingestion.oldest_queued_seconds != null) parts.push(`oldest ${formatDuration(ingestion.oldest_queued_seconds)}`);
  return parts.join(' · ');
}

function resourceHint(resources: OperationsSnapshot['resources']): string {
  return [
    resources.process_cpu_percent != null ? `CPU ${Math.round(resources.process_cpu_percent)}%` : 'CPU n/a',
    resources.process_memory_bytes != null ? formatBytes(resources.process_memory_bytes) : null,
  ]
    .filter(Boolean)
    .join(' · ');
}

function OperationsTiles({ snapshot }: { snapshot: OperationsSnapshot }) {
  const { questions, retrieval, providers, ingestion, degraded, resources, alerts } = snapshot;
  const failures = providers.reduce((sum, provider) => sum + provider.failures_15m, 0);
  return (
    <div className="adm-tiles adm-tiles-6">
      <AdminTile
        label="Questions"
        value={questions.last_15m}
        tone={tileTone(alerts, 'questions')}
        hint={`${questions.in_progress} running · ${questions.waiting} waiting`}
      />
      <AdminTile
        label="Retrieval time"
        value={retrieval.p95_ms}
        tone={tileTone(alerts, 'retrieval')}
        format={formatMs}
        emptyText="No data"
        hint={
          retrieval.p95_ms != null
            ? `p95 · p50 ${retrieval.p50_ms != null ? formatMs(retrieval.p50_ms) : 'n/a'}`
            : 'p95 · no searches in 15 minutes'
        }
      />
      <AdminTile
        label="Providers"
        value={providers.length > 0 ? failures : null}
        tone={tileTone(alerts, 'providers')}
        format={(n) => count(n, 'failure', 'failures')}
        emptyText="None configured"
        hint={providerHint(providers)}
      />
      <AdminTile
        label="Ingestion"
        value={ingestion.available ? ingestionTasks(ingestion.tasks) : null}
        error={!ingestion.available}
        tone={tileTone(alerts, 'ingestion')}
        format={(n) => count(n, 'task', 'tasks')}
        hint={ingestionHint(ingestion)}
      />
      <AdminTile
        label="Degraded answers"
        value={degraded.last_15m}
        tone={tileTone(alerts, 'degraded')}
        hint={degraded.share_15m != null ? `${formatShare(degraded.share_15m)} of answers` : 'No answers'}
      />
      <AdminTile
        label="CPU and memory"
        value={resources.memory_used_ratio}
        tone={tileTone(alerts, 'resources')}
        format={(ratio) => `${Math.round(ratio * 100)}%`}
        hint={resourceHint(resources)}
      />
    </div>
  );
}

/** The latest weekly answer-quality evaluation (DEPLOYMENT.md, "Weekly answer-quality evaluation"). */
function AnswerQualityPanel({ evaluation }: { evaluation: OperationsEvaluation }) {
  return (
    <div className="adm-panel">
      <h3 className="adm-panel-title">
        <ClipboardCheck size={18} aria-hidden="true" /> Answer quality
      </h3>
      {!evaluation.available ? (
        <p className="adm-muted-label">
          {evaluation.error ? 'Could not read the latest evaluation.' : 'No evaluation run yet.'}
        </p>
      ) : (
        <>
          <p className="adm-muted-label">
            {`Last run ${dateTime(evaluation.generated_at)}${evaluation.label ? ` · ${evaluation.label}` : ''}`}
            <span className="adm-tag">{reviewState(evaluation)}</span>
          </p>
          <dl className="adm-dl" aria-label="Latest answer-quality evaluation">
            <div>
              <dt>Unsupported claims</dt>
              <dd>{shareOrNa(evaluation.unsupported_claim_rate)}</dd>
            </div>
            <div>
              <dt>Citation correctness</dt>
              <dd>{shareOrNa(evaluation.citation_correctness)}</dd>
            </div>
            <div>
              <dt>Recall@10</dt>
              <dd>
                {shareOrNa(evaluation.recall_at_10)}
                {evaluation.recall_basis === 'provisional' && <span className="adm-tag">provisional</span>}
              </dd>
            </div>
            <div>
              <dt>T-codes</dt>
              <dd>{`wrong kept ${countOrNa(evaluation.tcode_false_acceptances)} · correct removed ${countOrNa(evaluation.tcode_false_rejections)}`}</dd>
            </div>
            <div>
              <dt>Questions judged</dt>
              <dd>{`${countOrNa(evaluation.questions_judged)} of ${countOrNa(evaluation.questions_evaluated)}`}</dd>
            </div>
            <div>
              <dt>Unsupported questions</dt>
              <dd>
                {evaluation.unsupported_question_pass_rate != null
                  ? `${formatShare(evaluation.unsupported_question_pass_rate)} handled as expected`
                  : 'n/a'}
              </dd>
            </div>
          </dl>
          {evaluation.lexical_only_questions ? (
            <p className="adm-muted-label">
              {`${evaluation.lexical_only_questions} questions used keyword-only retrieval, so this run does not measure the normal search.`}
            </p>
          ) : null}
          {evaluation.regressions.length > 0 ? (
            <>
              <p className="adm-muted-label">Worse than the accepted run</p>
              <ul className="adm-notice-list" role="list" aria-label="Worse than the accepted run">
                {evaluation.regressions.map((regression) => (
                  <li key={regression.metric} className="adm-notice-item">
                    <span className="adm-dot adm-dot-warn" aria-hidden="true" />
                    <span className="adm-notice-text">{regressionLine(regression)}</span>
                  </li>
                ))}
              </ul>
            </>
          ) : (
            evaluation.comparison_skipped && (
              <p className="adm-muted-label">{`Not compared with an accepted run: ${evaluation.comparison_skipped}.`}</p>
            )
          )}
        </>
      )}
    </div>
  );
}

function OperationsDetails({ snapshot }: { snapshot: OperationsSnapshot }) {
  const { alerts, providers } = snapshot;
  const recent = snapshot.errors.recent;
  return (
    <div className="adm-grid-2 adm-grid-tight">
      <div className="adm-panel">
        <h3 className="adm-panel-title">
          <Activity size={18} aria-hidden="true" /> Active alerts
        </h3>
        {alerts.length === 0 ? (
          <div className="adm-state adm-state-inline">
            <span className="adm-state-icon adm-state-icon-success" aria-hidden="true">
              <CheckCircle2 size={18} />
            </span>
            <span>No active alerts</span>
          </div>
        ) : (
          <ul className="adm-notice-list adm-notice-list-card" role="list" aria-label="Active alerts">
            {alerts.map((alert, index) => (
              <li key={`${alert.name}-${index}`} className="adm-notice-item">
                <span className={`adm-dot adm-dot-${alert.severity === 'critical' ? 'danger' : 'warn'}`} aria-hidden="true" />
                <span className="adm-notice-text">{alert.message}</span>
                <span className="adm-tag">{alert.severity}</span>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="adm-panel">
        <h3 className="adm-panel-title">
          <Server size={18} aria-hidden="true" /> LLM providers
        </h3>
        {providers.length === 0 ? (
          <p className="adm-muted-label">No provider is configured.</p>
        ) : (
          <dl className="adm-dl" aria-label="LLM providers in the last 15 minutes">
            {providers.map((provider) => (
              <div key={provider.provider}>
                <dt>{provider.provider}</dt>
                <dd>
                  {providerLine(provider)}
                  {provider.paused && <span className="adm-tag">paused</span>}
                </dd>
              </div>
            ))}
          </dl>
        )}
      </div>

      {recent.length > 0 && (
        <div className="adm-panel">
          <h3 className="adm-panel-title">
            <AlertTriangle size={18} aria-hidden="true" /> Recent errors
          </h3>
          <dl className="adm-dl" aria-label="Recent server errors">
            {recent.map((entry, index) => (
              <div key={`${entry.at}-${entry.request_id}-${index}`}>
                <dt>
                  {clock(entry.at)}
                  <span className="adm-dl-hint">{entry.route}</span>
                </dt>
                <dd>
                  {entry.error}
                  <span className="adm-dl-hint">{`Request ID ${entry.request_id}`}</span>
                </dd>
              </div>
            ))}
          </dl>
        </div>
      )}

      <AnswerQualityPanel evaluation={snapshot.evaluation} />
    </div>
  );
}

/**
 * Live health of answers, models, ingestion and the server, from GET /admin/operations. Loads on mount (unless
 * `initial` is given), every 30 seconds while mounted, and on Refresh. The same checks exist as Prometheus rules
 * (docker/monitoring/alerts.yml); this card warns only while someone has it open.
 */
export function OperationsCard({ initial }: { initial?: OperationsSnapshot }) {
  const [snapshot, setSnapshot] = useState<OperationsSnapshot | null>(initial ?? null);
  const [error, setError] = useState<string | null>(null);
  const spinner = useRefreshSpinner();
  const mounted = useRef(true);

  // State changes only after the request settles, never synchronously inside the effect that calls this. A failed
  // refresh keeps the last snapshot on screen and shows the error above it.
  const load = useCallback(async () => {
    const result = await apiGetOperations().then(
      (next) => ({ next, error: null }),
      (err: unknown) => ({ next: null, error: err instanceof Error ? err.message : 'Failed to load operations' }),
    );
    if (!mounted.current) return;
    setSnapshot((current) => result.next ?? current);
    setError(result.error);
  }, []);

  useEffect(() => {
    mounted.current = true;
    if (!initial) void load();
    const timer = window.setInterval(() => void load(), REFRESH_MS);
    return () => {
      mounted.current = false;
      window.clearInterval(timer);
    };
  }, [initial, load]);

  return (
    <section className="adm-card" aria-labelledby="admin-operations-title">
      <AdminCardHeader
        title="Operations"
        titleId="admin-operations-title"
        description="Live health of answers, models, ingestion and the server (last 15 minutes)"
        actions={
          <>
            {snapshot && <span className="adm-muted-label">{`Updated ${clock(snapshot.generated_at)}`}</span>}
            <button
              type="button"
              className="adm-btn"
              disabled={spinner.spinning}
              aria-busy={spinner.spinning}
              onClick={() => {
                spinner.start();
                void load().finally(spinner.stop);
              }}
            >
              <RefreshCw size={16} aria-hidden="true" className={spinner.spinning ? 'animate-spin' : ''} /> Refresh
            </button>
          </>
        }
      />

      {error && (
        <p className="org-alert" role="alert">
          {snapshot ? `Could not refresh: ${error}` : error}
        </p>
      )}

      {snapshot ? (
        <>
          <OperationsTiles snapshot={snapshot} />
          <OperationsDetails snapshot={snapshot} />
        </>
      ) : (
        !error && (
          <div className="adm-skeleton-list" role="status" aria-label="Loading operations">
            <span className="adm-skeleton" />
            <span className="adm-skeleton" />
            <span className="adm-skeleton" />
          </div>
        )
      )}
    </section>
  );
}
