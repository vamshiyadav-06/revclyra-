import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { Check, Server, ShieldCheck } from 'lucide-react';
import { apiGetSystemConfig } from '../../services/api';
import type { EmbeddingModelStatus, OperationsSnapshot, RuntimeDiagnostics, SystemConfig } from '../../services/api';
import { AdminCardHeader } from '../../components/admin/shell/AdminCardHeader';
import { LlmProvidersPanel } from '../../components/admin/LlmProvidersPanel';
import { OperationsCard } from './OperationsCard';

interface AdminSystemPageProps {
  /** Preloaded configuration (tests); the page fetches it when omitted. */
  initial?: SystemConfig;
  /** Preloaded operations snapshot (tests); the Operations card fetches it when omitted. */
  initialOperations?: OperationsSnapshot;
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
      hint:
        retrieval.profile === 'minilm'
          ? 'Dense ranking, stored chunk vectors and chat memory'
          : 'Chat memory and the base chunk vectors (kept for rollback, not used for ranking)',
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

const shortRev = (revision?: string | null) => (revision ? revision.slice(0, 8) : 'unpinned');

function modelLine(model: EmbeddingModelStatus): string {
  const dims = model.observed_dimensions ?? model.loaded_dimensions ?? model.expected_dimensions;
  const parts = [
    `${model.model ?? 'unknown'}@${shortRev(model.revision)}`,
    `${model.runtime ?? '?'} ${model.device ?? ''} ${model.precision ?? ''}`.trim(),
    dims != null ? `${dims}-d` : null,
    model.load_seconds != null ? `loaded in ${model.load_seconds.toFixed(1)} s` : null,
    model.integrity ? `integrity ${model.integrity.status}` : null,
  ];
  return parts.filter(Boolean).join(' · ');
}

/** Live process state: what is loaded, how inference is queueing, and how much of the corpus is searchable. */
export function RuntimePanel({ runtime }: { runtime: RuntimeDiagnostics }) {
  const { embedding, retrieval, features } = runtime;
  const schedulers = Object.values(embedding.schedulers);
  const degraded = Object.values(retrieval.degraded_lexical_only_searches).reduce((a, b) => a + b, 0);
  const coverage = retrieval.index_coverage;
  return (
    <dl className="adm-dl" aria-label="Live embedding runtime">
      <div>
        <dt>Required models</dt>
        <dd>
          {embedding.required_ready ? 'Ready' : 'Not ready'} (
          {Object.entries(embedding.required_states)
            .map(([role, state]) => `${role}: ${state}`)
            .join(', ')}
          )
        </dd>
      </div>
      {embedding.models.map((model) => (
        <div key={`${model.role}:${model.profile}:${model.runtime}`}>
          <dt>
            {model.role === 'dense' ? 'Loaded retrieval model' : 'Loaded base model'}
            <span className="adm-dl-hint">state: {model.state}</span>
          </dt>
          <dd>
            {modelLine(model)}
            {model.error && <span className="adm-tag">{model.error}</span>}
          </dd>
        </div>
      ))}
      {schedulers.map((sched) => (
        <div key={sched.name}>
          <dt>
            Inference queue {sched.name}
            <span className="adm-dl-hint">queued questions · bulk · p95 encode · rejected · timeouts</span>
          </dt>
          <dd>
            {sched.queue.interactive} · {sched.queue.bulk} · {sched.encode_ms.p95 != null ? `${sched.encode_ms.p95} ms` : 'n/a'} ·{' '}
            {sched.counters.rejected_interactive ?? 0} · {(sched.counters.timeouts_interactive ?? 0) + (sched.counters.timeouts_bulk ?? 0)}
          </dd>
        </div>
      ))}
      <div>
        <dt>Dense retrieval backend</dt>
        <dd>
          {retrieval.dense_backend} · index {retrieval.index_ready ? 'built' : 'not built'}
        </dd>
      </div>
      {Object.entries(coverage.profiles).map(([profile, row]) => (
        <div key={profile}>
          <dt>
            Vector coverage ({profile})<span className="adm-dl-hint">chunks searchable by dense retrieval</span>
          </dt>
          <dd>
            {row.compatible} of {row.indexed_chunks}
            {row.missing_or_incompatible > 0 && <span className="adm-tag">{row.missing_or_incompatible} missing or incompatible</span>}
          </dd>
        </div>
      ))}
      <div>
        <dt>Lexical-only fallbacks</dt>
        <dd>{degraded === 0 ? 'None since start' : `${degraded} searches ran without dense retrieval`}</dd>
      </div>
      {Object.entries(features).map(([name, feature]) => (
        <div key={name}>
          <dt>{name === 'relevance_gate' ? 'Repository relevance gate' : 'Cross-encoder rerank'}</dt>
          <dd>
            {feature.enabled ? 'Enabled' : 'Disabled'} · {feature.state ?? feature.anchors ?? 'unknown'}
            {(feature.error || feature.anchor_error) && <span className="adm-tag">{feature.error ?? feature.anchor_error}</span>}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/**
 * System configuration (moved from the former AdminDashboard "System & Security Policy" tab), below the
 * Operations card (live health and alerts). The configuration card shows live settings from the backend, never
 * hard-coded copies. The locked accounts list moved to its own page, Login lockouts.
 */
export function AdminSystemPage({ initial, initialOperations }: AdminSystemPageProps = {}) {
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
      <OperationsCard initial={initialOperations} />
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
        {systemConfig?.runtime && (
          <div className="adm-panel">
            <h3 className="adm-panel-title">
              <Server size={18} aria-hidden="true" /> Live embedding runtime
            </h3>
            <RuntimePanel runtime={systemConfig.runtime} />
          </div>
        )}
        <LlmProvidersPanel />
      </section>
    </div>
  );
}
