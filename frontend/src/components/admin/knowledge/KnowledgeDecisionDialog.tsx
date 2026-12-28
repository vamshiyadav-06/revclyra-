import { useId, useState } from 'react';
import { Loader2 } from 'lucide-react';
import { OrgModal } from '../../organisation/OrgDialog';
import type { KnowledgeReadiness, KnowledgeUpdateSummary } from '../../../services/api';
import { REQUIREMENTS } from './knowledgeText';

export type ConfirmedDecision = 'approve' | 'reject' | 'retry';

const TEXT: Record<ConfirmedDecision, { title: string; confirm: string; body: string }> = {
  approve: {
    title: 'Approve', confirm: 'Approve & update',
    body: 'RevClyra checks the source again, splits the document into passages, embeds them and runs the quality checks. It is published as a new knowledge version only if every mandatory check passes.',
  },
  retry: {
    title: 'Retry', confirm: 'Retry',
    body: 'The same approved revision is processed again from the start. The knowledge base changes only if every mandatory check passes.',
  },
  reject: {
    title: 'Reject', confirm: 'Reject',
    body: 'The update is closed and not added to the knowledge base. Nothing is deleted; it stays listed under Closed. A rejection cannot be undone here.',
  },
};

/** What the source settings still need before this update can be processed, and what is only worth knowing. */
export function ReadinessNotice({ readiness, sourceName, onManageSource }: {
  readiness: KnowledgeReadiness | null | undefined; sourceName: string; onManageSource?: () => void;
}) {
  if (!readiness || (readiness.missing.length === 0 && readiness.warnings.length === 0)) return null;
  const blocked = readiness.missing.length > 0;
  const codes = [...readiness.missing, ...readiness.warnings];
  return (
    <div className={blocked ? 'org-alert ki-ready' : 'org-notice ki-ready'} role={blocked ? 'alert' : 'status'}>
      {blocked && <strong>This update cannot be processed yet. Change the settings of {sourceName}:</strong>}
      <ul>
        {codes.map((code) => (
          <li key={code}>{REQUIREMENTS[code]?.problem ?? code} {REQUIREMENTS[code]?.enable}</li>
        ))}
      </ul>
      {onManageSource && (
        <button type="button" className="org-btn" onClick={onManageSource}>Manage source</button>
      )}
    </div>
  );
}

/** Confirmation for approve, reject (with an optional reason) and retry. */
export function KnowledgeDecisionDialog({ update, decision, busy, error, onConfirm, onCancel, onManageSource }: {
  update: KnowledgeUpdateSummary; decision: ConfirmedDecision; busy: boolean; error: string | null;
  onConfirm: (note?: string) => void; onCancel: () => void; onManageSource?: () => void;
}) {
  const [reason, setReason] = useState('');
  const reasonId = useId();
  const text = TEXT[decision];
  const blocked = decision !== 'reject' && (update.readiness?.missing.length ?? 0) > 0;
  return (
    <OrgModal title={`${text.title} ${update.ref}?`} onClose={busy ? () => undefined : onCancel}>
      <p><strong>{update.title}</strong></p>
      <p>{text.body}</p>
      {decision !== 'reject' && (
        <ReadinessNotice readiness={update.readiness} sourceName={update.source?.name ?? 'the source'} onManageSource={onManageSource} />
      )}
      {decision === 'reject' && (
        <div className="org-field">
          <label htmlFor={reasonId}>Reason (optional)</label>
          <textarea id={reasonId} className="org-textarea" rows={3} maxLength={300} value={reason}
            onChange={(event) => setReason(event.target.value)} />
          <small>Saved in the history of this update. Up to 300 characters.</small>
        </div>
      )}
      {error && <p className="org-alert" role="alert">{error}</p>}
      <div className="org-modal-actions">
        <button type="button" className="org-btn org-btn-ghost" onClick={onCancel} disabled={busy}>Cancel</button>
        <button type="button" className={`org-btn ${decision === 'reject' ? 'org-btn-danger' : 'org-btn-primary'}`}
          disabled={busy || blocked} onClick={() => onConfirm(reason.trim() || undefined)}>
          {busy && <Loader2 size={14} className="animate-spin" aria-hidden="true" />}
          {text.confirm}
        </button>
      </div>
    </OrgModal>
  );
}
