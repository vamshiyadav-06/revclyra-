import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { Check, Server, ShieldCheck } from 'lucide-react';
import { apiGetSystemConfig } from '../../services/api';
import type { SystemConfig } from '../../services/api';
import { AdminCardHeader } from '../../components/admin/shell/AdminCardHeader';

interface AdminSystemPageProps {
  /** Preloaded configuration (tests); the page fetches it when omitted. */
  initial?: SystemConfig;
}

interface ConfigRow {
  label: string;
  hint?: string;
  value: ReactNode;
}

function configRows(config: SystemConfig): ConfigRow[] {
  const retrieval = config.retrieval_embedding;
  return [
    {
      label: 'Retrieval embedding model',
      value: retrieval.model ? `${retrieval.model} (profile ${retrieval.profile})` : `Unknown profile: ${retrieval.profile}`,
    },
    { label: 'Retrieval vector dimensions', value: retrieval.dimensions != null ? `${retrieval.dimensions}` : 'Unknown' },
    {
      label: 'Base embedding model',
      hint: 'Stored chunk vectors, chat memory and the relevance gate',
      value: `${config.embedding_model} (${config.embedding_dim} dimensions)`,
    },
    {
      label: 'Answer models, in order',
      value:
        config.answer_model_chain.length === 0 ? (
          'None: no allowed provider has an API key'
        ) : (
          <ol className="adm-model-chain">
            {config.answer_model_chain.map((step) => (
              <li key={`${step.provider}:${step.model}:${step.last_resort}`} className="adm-model-chain-item">
                {step.provider} · {step.model}
                {step.last_resort && <span className="adm-tag">last resort</span>}
              </li>
            ))}
          </ol>
        ),
    },
    { label: 'Similarity threshold', value: config.similarity_threshold.toFixed(2) },
    { label: 'Internal evidence threshold', value: config.internal_evidence_threshold.toFixed(2) },
    { label: 'Answer grounding threshold', value: config.grounding_threshold.toFixed(2) },
    { label: 'Admin API key', value: config.admin_api_key_enabled ? 'Enabled' : 'Disabled' },
    { label: 'Signed-in administrator', value: config.signed_in_admin },
  ];
}

/**
 * System configuration (moved from the former AdminDashboard "System & Security Policy" tab).
 * The configuration card shows live settings from the backend, never hard-coded copies. The locked
 * accounts list moved to its own page, Login lockouts.
 */
export function AdminSystemPage({ initial }: AdminSystemPageProps = {}) {
  const [systemConfig, setSystemConfig] = useState<SystemConfig | null>(initial ?? null);
  const [systemError, setSystemError] = useState<string | null>(null);

  useEffect(() => {
    if (initial) return;
    apiGetSystemConfig()
      .then(setSystemConfig)
      .catch((err: Error) => setSystemError(err.message));
  }, [initial]);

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
                    <code>/documents/*</code>, <code>/knowledge/brim/*</code> and <code>/admin/documents/ingest</code> accept a signed-in
                    administrator or the admin API key; each use of the key is audited. <code>/rag-inspect/*</code> and the other{' '}
                    <code>/admin/*</code> endpoints accept a signed-in administrator only. Regular user tokens receive 403 Forbidden.
                  </span>
                </div>
              </li>
              <li>
                <Check size={16} aria-hidden="true" />
                <div>
                  <strong>API response sanitisation</strong>
                  <span>
                    In <code>/chats/{'{chat_id}'}/messages</code> and the streamed answer from <code>/chats/{'{chat_id}'}/messages/stream</code>,
                    citations, source metadata, scores and model names are stripped for all non-admin users.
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
                {configRows(systemConfig).map(({ label, hint, value }) => (
                  <div key={label}>
                    <dt>
                      {label}
                      {hint && <span className="adm-dl-hint">{hint}</span>}
                    </dt>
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
