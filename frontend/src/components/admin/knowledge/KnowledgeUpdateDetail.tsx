import { useEffect, useEffectEvent, useRef, useState } from 'react';
import { ExternalLink, Loader2 } from 'lucide-react';
import { OrgModal } from '../../organisation/OrgDialog';
import { apiKnowledgeDecision, apiKnowledgeUpdate, type KnowledgeUpdateDetail as Detail } from '../../../services/api';
import { KnowledgeChecks, KnowledgeDuplicate } from './KnowledgeChecks';
import { KnowledgeRetrievalEvaluationView } from './KnowledgeRetrievalEvaluation';
import { ReadinessNotice, type ConfirmedDecision } from './KnowledgeDecisionDialog';
import {
  BADGE, CHECK_LABELS, FAILURE_STAGES, STATE_LABELS, approvalReasons, codeMessage, formatWhen, inProgress,
  progressSteps, proposedChange, stagingText, stateTone, validationWarnings,
} from './knowledgeText';

const message = (err: unknown) => (err instanceof Error ? codeMessage(err.message) : 'The request failed.');

/** Everything recorded about one update. Values that were not recorded are named as such, never filled in. */
export function KnowledgeUpdateView({ detail, busy = null, versionNumber, monitoringOn = true, onAction, onManageSource }: {
  detail: Detail;
  busy?: string | null;
  versionNumber?: number | null;
  monitoringOn?: boolean;
  onAction: (decision: string) => void;
  onManageSource?: () => void;
}) {
  const { state, failure } = detail;
  const conflicts = detail.analysis.conflicts ?? [];
  const checks = detail.evaluation.checks ?? [];
  const validatedAt = detail.evaluation.validated_at ? `${detail.evaluation.validated_at}Z` : null; // recorded in UTC, without a zone
  const warnings = validationWarnings(detail);
  const blocked = (detail.readiness?.missing.length ?? 0) > 0;
  const actions: { decision: string; label: string; tone: string; disabled?: boolean }[] = [];
  if (detail.awaiting_decision) actions.push({ decision: 'approve', label: 'Approve', tone: 'org-btn-primary', disabled: blocked });
  if (state === 'PENDING_APPROVAL') actions.push({ decision: 'hold', label: 'Hold', tone: 'org-btn-ghost' });
  if (state === 'ON_HOLD') actions.push({ decision: 'resume', label: 'Back to pending', tone: 'org-btn-ghost' });
  if (state === 'QUARANTINED' && detail.evaluation.quarantine_reason === 'EXPERT_REVIEW_REQUIRED') {
    actions.push({ decision: 'expert_confirm', label: 'SAP expert confirmed: process and validate again', tone: 'org-btn-primary' });
  }
  if (failure?.can_retry) actions.push({ decision: 'retry', label: 'Retry', tone: 'org-btn-primary', disabled: blocked });
  if (detail.awaiting_decision || state === 'FAILED' || state === 'QUARANTINED') {
    actions.push({ decision: 'reject', label: 'Reject', tone: 'org-btn-danger' });
  }

  return (
    <div className="ki-detail">
      <p><span className={BADGE[stateTone(state)]}>{STATE_LABELS[state] ?? state}</span>
        {detail.error_code && state !== 'FAILED' && <span className="ki-muted"> {codeMessage(detail.error_code)}</span>}</p>

      {(inProgress(state) || state === 'PUBLISHED') && (
        <section aria-label="Progress" className="ki-progress">
          {inProgress(state) && <progress max={100} value={detail.progress} aria-label={`${detail.progress}% done`} />}
          <ol>
            {progressSteps(state, detail.progress).map((step) => (
              <li key={step.label} className={`is-${step.status}`} aria-current={step.status === 'current' ? 'step' : undefined}>{step.label}</li>
            ))}
          </ol>
          {inProgress(state) && !monitoringOn && <p className="ki-muted">Monitoring is switched off on this server, so processing does not start.</p>}
          {state === 'PUBLISHED' && versionNumber != null && <p className="ki-muted">Published as knowledge version {versionNumber}.</p>}
        </section>
      )}

      {failure && (
        <section className="org-alert ki-failure" aria-label="Failure details">
          <dl className="ki-facts">
            <dt>Failed stage</dt><dd>{failure.stage ? FAILURE_STAGES[failure.stage] ?? failure.stage : 'not recorded'}</dd>
            <dt>Reason</dt><dd>{failure.code ? `${codeMessage(failure.code)} (${failure.code})` : 'not recorded'}</dd>
            {failure.failed_checks.length > 0 && (
              <><dt>Failed checks</dt><dd>{failure.failed_checks.map((name) => CHECK_LABELS[name] ?? name).join(', ')}</dd></>
            )}
            <dt>Error message</dt><dd className="ki-break">{failure.message ?? 'not recorded'}</dd>
            {failure.exception_type && <><dt>Exception type</dt><dd>{failure.exception_type}</dd></>}
            <dt>Can be retried</dt>
            <dd>{!failure.can_retry ? 'No: this revision has no recorded approval' : blocked ? 'Yes, once the source settings below are complete' : 'Yes'}</dd>
            <dt>Failed at</dt><dd>{failure.at ? formatWhen(failure.at) : 'not recorded'}</dd>
          </dl>
          {checks.length > 0 && (
            <>
              {/* A retried update can stop before validation; its checks are then from the earlier attempt. */}
              <h4>{failure.code === 'VALIDATION_FAILED' ? 'Validation summary'
                : `Validation summary of an earlier attempt${validatedAt ? ` (${formatWhen(validatedAt)})` : ''}`}</h4>
              <KnowledgeChecks checks={checks} limits={detail.check_limits} />
            </>
          )}
        </section>
      )}
      {detail.duplicate && <KnowledgeDuplicate duplicate={detail.duplicate} />}
      {(detail.awaiting_decision || failure?.can_retry) && (
        <ReadinessNotice readiness={detail.readiness} sourceName={detail.source?.name ?? 'the source'} onManageSource={onManageSource} />
      )}

      <dl className="ki-facts">
        <dt>Update ID</dt><dd>{detail.ref}</dd>
        <dt>Document title</dt><dd className="ki-break">{detail.title}</dd>
        <dt>Source</dt><dd>{detail.source?.name ?? '—'}</dd>
        <dt>Product</dt><dd>{detail.sap_product ?? '—'}{detail.sap_modules.length > 0 && ` (${detail.sap_modules.join(', ')})`}</dd>
        <dt>Release</dt><dd>{detail.sap_release ?? 'not stated by the source'}</dd>
        <dt>Classification</dt><dd>{detail.classification}</dd>
        <dt>Proposed change</dt><dd>{proposedChange(detail)}</dd>
        <dt>Confidence</dt><dd>{Math.round(detail.relevance * 100)}% relevance to SAP BRIM (the only score recorded)</dd>
        <dt>Detected</dt><dd>{formatWhen(detail.detected_at)}</dd>
        <dt>Official publication date</dt><dd>{detail.published_at ? formatWhen(detail.published_at) : 'not stated by the source'}</dd>
        {detail.awaiting_decision && (<><dt>Approval expires</dt><dd>{formatWhen(detail.expires_at)}</dd></>)}
        {detail.canonical_url && (
          <><dt>SAP document</dt><dd className="ki-break">
            {detail.canonical_url.startsWith('https://')
              ? <a href={detail.canonical_url} target="_blank" rel="noopener noreferrer">{detail.canonical_url} <ExternalLink size={12} aria-label="(opens in a new tab)" /></a>
              : detail.canonical_url}</dd></>
        )}
        {detail.approved_via && (<><dt>Approved</dt><dd>{formatWhen(detail.approved_at)} via {detail.approved_via}</dd></>)}
        {stagingText(detail.staging) && (<><dt>Knowledge base copy</dt><dd>{stagingText(detail.staging)}</dd></>)}
      </dl>

      {detail.awaiting_decision && (
        <>
          <h4>Why approval is required</h4>
          <ul className="ki-list">{approvalReasons(detail).map((reason) => <li key={reason}>{reason}</li>)}</ul>
        </>
      )}
      <h4>Summary</h4>
      <pre className="ki-summary">{detail.summary}</pre>
      <h4>Validation warnings</h4>
      {warnings.length === 0 ? <p className="ki-muted">None recorded.</p>
        : <ul className="ki-list">{warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul>}
      <h4>Conflicts with verified knowledge</h4>
      {conflicts.length === 0 ? <p className="ki-muted">None recorded.</p>
        : <ul className="ki-list">{conflicts.map((c, i) => <li key={i}><strong>{c.identifier}</strong>: {c.claim}</li>)}</ul>}
      {checks.length > 0 && !failure && (
        <>
          <h4>Quality checks</h4>
          <KnowledgeChecks checks={checks} limits={detail.check_limits} />
        </>
      )}
      {detail.evaluation.retrieval_evaluation && <KnowledgeRetrievalEvaluationView report={detail.evaluation.retrieval_evaluation} />}
      <h4>History</h4>
      <ol className="ki-events">
        {detail.events.map((event, i) => (
          <li key={i}>{formatWhen(event.at)}: {event.from ? `${STATE_LABELS[event.from] ?? event.from} → ` : ''}
            {STATE_LABELS[event.to] ?? event.to} ({event.channel}){event.detail?.note ? `. Reason: ${event.detail.note}` : ''}</li>
        ))}
      </ol>
      {actions.length > 0 && (
        <div className="org-modal-actions">
          {actions.map((a) => (
            <button key={a.decision} type="button" className={`org-btn ${a.tone}`} disabled={busy !== null || a.disabled}
              title={a.disabled ? 'Source settings are missing; see the message above' : undefined}
              onClick={() => onAction(a.decision)}>
              {busy === a.decision && <Loader2 size={14} className="animate-spin" aria-hidden="true" />}
              {a.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

/** Loads one update and follows it while it is processed. Approve, reject and retry are confirmed by the page. */
export function KnowledgeUpdateDetail({ updateKey, revision, openedByPage, versionNumber, monitoringOn, onClose, onChanged, onConfirm, onManageSource }: {
  updateKey: string;
  /** Changes when the page changed the update or its source: read it again. */
  revision: number;
  /** Opened to show progress, not by the administrator: not recorded as "View details". */
  openedByPage: boolean;
  versionNumber: (ref: string) => number | null;
  monitoringOn: boolean;
  onClose: () => void;
  onChanged: () => void;
  onConfirm: (update: Detail, decision: ConfirmedDecision) => void;
  onManageSource: (sourceId: string) => void;
}) {
  const [detail, setDetail] = useState<Detail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const opened = useRef(openedByPage);

  const show = useEffectEvent((next: Detail) => {
    if (detail && detail.state !== next.state) onChanged(); // keep the table and the versions in step
    setDetail(next);
    setError(null);
  });
  const load = useEffectEvent(() => {
    const background = opened.current;
    opened.current = true; // only the first read is the administrator opening the update
    void apiKnowledgeUpdate(updateKey, background).then((next) => show(next), (err: unknown) => setError(message(err)));
  });
  useEffect(() => {
    load();
  }, [updateKey, revision]);

  const running = detail !== null && inProgress(detail.state);
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => load(), 3_000);
    return () => window.clearInterval(timer);
  }, [running]);

  const act = async (decision: string) => {
    if (!detail) return;
    if (decision === 'approve' || decision === 'reject' || decision === 'retry') {
      onConfirm(detail, decision);
      return;
    }
    setBusy(decision);
    try {
      await apiKnowledgeDecision(detail.id, decision, detail.fingerprint);
      setDetail(await apiKnowledgeUpdate(updateKey, true));
      setError(null);
      onChanged();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(null);
    }
  };

  const sourceId = detail?.source?.id;
  return (
    <OrgModal title={detail ? `${detail.ref}: ${detail.title}` : 'Update'} onClose={onClose} wide>
      {!detail && !error && <p className="ki-muted" role="status"><Loader2 size={14} className="animate-spin" aria-hidden="true" /> Loading…</p>}
      {error && <p className="org-alert" role="alert">{error}</p>}
      {detail && (
        <KnowledgeUpdateView detail={detail} busy={busy} versionNumber={versionNumber(detail.ref)} monitoringOn={monitoringOn}
          onAction={(decision) => void act(decision)} onManageSource={sourceId ? () => onManageSource(sourceId) : undefined} />
      )}
    </OrgModal>
  );
}
