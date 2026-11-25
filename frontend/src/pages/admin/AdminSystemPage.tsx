import { useEffect, useState } from 'react';
import { Check, Server, ShieldCheck } from 'lucide-react';
import { apiGetSystemConfig } from '../../services/api';
import type { SystemConfig } from '../../services/api';
import { AdminCardHeader } from '../../components/admin/shell/AdminCardHeader';

/**
 * System configuration (moved from the former AdminDashboard "System & Security Policy" tab).
 * The configuration card shows live settings from the backend, never hard-coded copies. The locked
 * accounts list moved to its own page, Login lockouts.
 */
export function AdminSystemPage() {
  const [systemConfig, setSystemConfig] = useState<SystemConfig | null>(null);
  const [systemError, setSystemError] = useState<string | null>(null);

  useEffect(() => {
    apiGetSystemConfig()
      .then(setSystemConfig)
      .catch((err: Error) => setSystemError(err.message));
  }, []);

  return (
    <div className="adm-stack">
      <section className="adm-card" aria-labelledby="admin-system-title">
        <AdminCardHeader
          title="System configuration"
          titleId="admin-system-title"
          description="Backend security posture, access control enforcement and the live model configuration."
        />

        <div className="adm-grid-2 adm-grid-tight">
          <div className="adm-panel">
            <h3 className="adm-panel-title adm-panel-title-success">
              <ShieldCheck size={18} aria-hidden="true" /> Access control &amp; data isolation
            </h3>
            <ul className="adm-check-list">
              <li>
                <Check size={16} aria-hidden="true" />
                <div>
                  <strong>Sources section removed from user UI</strong>
                  <span>Regular chat users do not see citations, web source URLs, technical source type badges, or internal document titles.</span>
                </div>
              </li>
              <li>
                <Check size={16} aria-hidden="true" />
                <div>
                  <strong>Backend permissions enforced</strong>
                  <span>
                    All endpoints under <code>/documents/*</code> and <code>/rag-inspect/*</code> strictly require authenticated administrator
                    credentials or valid admin API key. Standard user tokens receive 403 Forbidden.
                  </span>
                </div>
              </li>
              <li>
                <Check size={16} aria-hidden="true" />
                <div>
                  <strong>API response sanitisation</strong>
                  <span>
                    In <code>/chats/{'{chat_id}'}/messages</code>, citations and source metadata are stripped from the response payload for all
                    non-admin users.
                  </span>
                </div>
              </li>
            </ul>
          </div>

          <div className="adm-panel">
            <h3 className="adm-panel-title">
              <Server size={18} aria-hidden="true" /> Vector &amp; model configuration
            </h3>
            {systemError ? (
              <p className="org-alert" role="alert">
                {systemError}
              </p>
            ) : !systemConfig ? (
              <div className="adm-skeleton-list" role="status" aria-label="Loading configuration">
                <span className="adm-skeleton" />
                <span className="adm-skeleton" />
                <span className="adm-skeleton" />
              </div>
            ) : (
              <dl className="adm-dl">
                {[
                  ['Embedding model', systemConfig.embedding_model],
                  ['Vector dimensions', `${systemConfig.embedding_dim}`],
                  ['Answer model', `${systemConfig.llm_model} (${systemConfig.llm_provider})`],
                  ['Similarity threshold', systemConfig.similarity_threshold.toFixed(2)],
                  ['Internal evidence threshold', systemConfig.internal_evidence_threshold.toFixed(2)],
                  ['Grounding threshold', systemConfig.grounding_threshold.toFixed(2)],
                  ['Admin API key', systemConfig.admin_api_key_enabled ? 'Enabled' : 'Disabled'],
                  ['Signed-in administrator', systemConfig.signed_in_admin],
                ].map(([label, value]) => (
                  <div key={label}>
                    <dt>{label}</dt>
                    <dd>{value}</dd>
                  </div>
                ))}
              </dl>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}
