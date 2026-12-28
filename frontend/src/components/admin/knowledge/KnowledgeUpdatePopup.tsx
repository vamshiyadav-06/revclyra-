import { useEffect, useEffectEvent, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Loader2 } from 'lucide-react';
import { OrgModal } from '../../organisation/OrgDialog';
import {
  apiKnowledgeDecision,
  apiKnowledgeUpdate,
  apiNotificationAction,
  type AppNotification,
  type KnowledgeUpdateDetail,
} from '../../../services/api';
import { ReadinessNotice } from './KnowledgeDecisionDialog';
import { codeMessage, formatWhen } from './knowledgeText';

/**
 * The administrator popup for a new knowledge update. Shows the detected facts from the backend, and decides
 * through the same approval endpoint as the Knowledge Intelligence page (exact revision via its fingerprint).
 * Closing marks it read so it does not pop up again; "Remind me later" hides it for a day.
 */
export function KnowledgeUpdatePopup({ notification, onDone }: { notification: AppNotification; onDone: () => void }) {
  const navigate = useNavigate();
  const [update, setUpdate] = useState<KnowledgeUpdateDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useEffectEvent(() => {
    if (!notification.update_id) return;
    apiKnowledgeUpdate(notification.update_id, true).then(setUpdate, (err: unknown) =>
      setError(err instanceof Error ? codeMessage(err.message) : 'Could not load the update.'));
  });
  useEffect(() => {
    load();
  }, [notification.id]);

  const finish = (action: 'read' | 'snooze') => {
    void apiNotificationAction(notification.id, action).catch(() => undefined).finally(onDone);
  };

  const decide = async (decision: 'approve' | 'reject') => {
    if (!update) return;
    setBusy(decision);
    setError(null);
    try {
      await apiKnowledgeDecision(update.id, decision, update.fingerprint);
      finish('read');
    } catch (err: unknown) {
      setError(err instanceof Error ? codeMessage(err.message) : 'The decision could not be saved.');
      setBusy(null);
    }
  };

  return (
    <OrgModal
      title="New SAP BRIM update available"
      onClose={() => finish('read')}
      description="RevClyra has discovered new information that may improve its knowledge base. Approval authorizes processing; it is published only if the automated quality checks pass."
    >
      {!update && !error && (
        <p className="adm-popover-note" role="status">
          <Loader2 size={14} className="animate-spin" aria-hidden="true" /> Loading update…
        </p>
      )}
      {update && (
        <dl className="ki-facts">
          <dt>Update</dt>
          <dd>{update.ref}</dd>
          <dt>Product</dt>
          <dd>{update.sap_product ?? '—'}</dd>
          <dt>Modules</dt>
          <dd>{update.sap_modules.join(', ') || 'none detected'}</dd>
          <dt>Release</dt>
          <dd>{update.sap_release ?? 'not stated by the source'}</dd>
          <dt>Source</dt>
          <dd>{update.source?.name ?? '—'}</dd>
          <dt>Classification</dt>
          <dd>{update.classification}</dd>
          <dt>Detected</dt>
          <dd>{formatWhen(update.detected_at)}</dd>
          {update.requires_expert && (
            <>
              <dt>Attention</dt>
              <dd>Contains conflicts or unverified identifiers: expert review will be required.</dd>
            </>
          )}
        </dl>
      )}
      {update?.awaiting_decision && <ReadinessNotice readiness={update.readiness} sourceName={update.source?.name ?? 'the source'} />}
      {error && (
        <p className="org-alert" role="alert">
          {error}
        </p>
      )}
      <div className="org-modal-actions">
        <button type="button" className="org-btn org-btn-ghost" onClick={() => finish('snooze')} disabled={busy !== null}>
          Remind me later
        </button>
        <button
          type="button"
          className="org-btn org-btn-ghost"
          disabled={busy !== null}
          onClick={() => {
            navigate(`/admin/knowledge?update=${encodeURIComponent(update?.ref ?? notification.update_id ?? '')}`);
            finish('read');
          }}
        >
          View details
        </button>
        <button type="button" className="org-btn org-btn-danger" onClick={() => void decide('reject')}
          disabled={!update || !update.awaiting_decision || busy !== null}>
          {busy === 'reject' && <Loader2 size={14} className="animate-spin" aria-hidden="true" />}
          Reject
        </button>
        <button type="button" className="org-btn org-btn-primary" onClick={() => void decide('approve')}
          disabled={!update || !update.awaiting_decision || busy !== null || (update.readiness?.missing.length ?? 0) > 0}>
          {busy === 'approve' && <Loader2 size={14} className="animate-spin" aria-hidden="true" />}
          Approve &amp; update
        </button>
      </div>
    </OrgModal>
  );
}
