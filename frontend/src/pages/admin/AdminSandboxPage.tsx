import { useState } from 'react';
import { AlertTriangle, Eye, Layers, RefreshCw } from 'lucide-react';
import { apiTestSimilaritySearch } from '../../services/api';
import { AdminCardHeader } from '../../components/admin/shell/AdminCardHeader';

const samplePrompts = [
  'How does Convergent Invoicing aggregate billable items in SAP BRIM?',
  'What is a provider contract in Subscription Order Management (SOM)?',
  'How do pricing trees and allowances operate in SAP Convergent Charging?',
  'What are the integration touchpoints between FICA and General Ledger in BRIM?',
];

/** Retrieval & chunk sandbox (moved from the former AdminDashboard "Sandbox" tab; same API call). */
export function AdminSandboxPage() {
  const [testQuery, setTestQuery] = useState('How does Convergent Invoicing aggregate billable items in SAP BRIM?');
  const [testTopK, setTestTopK] = useState(6);
  const [includeWeb, setIncludeWeb] = useState(false);
  const [sandboxRunning, setSandboxRunning] = useState(false);
  const [sandboxResult, setSandboxResult] = useState<any | null>(null);
  const [sandboxError, setSandboxError] = useState<string | null>(null);

  const handleRunSandbox = async (queryToRun?: string) => {
    const q = queryToRun || testQuery;
    if (!q.trim()) return;
    setSandboxRunning(true);
    setSandboxError(null);
    try {
      const data = await apiTestSimilaritySearch(q.trim(), testTopK, includeWeb);
      setSandboxResult(data);
    } catch (err: any) {
      setSandboxError(err.message || 'Failed to execute similarity inspection');
    } finally {
      setSandboxRunning(false);
    }
  };

  return (
    <div className="adm-stack">
      <section className="adm-card" aria-labelledby="admin-sandbox-title">
        <AdminCardHeader
          title="Retrieval sandbox"
          titleId="admin-sandbox-title"
          description="Run a query through the retrieval engine to inspect chunks, similarity, rerank scores and the winning evidence. Never shown to regular users."
        />

        <form
          className="adm-form"
          onSubmit={(event) => {
            event.preventDefault();
            void handleRunSandbox();
          }}
        >
          <div className="org-field">
            <label htmlFor="admin-sandbox-query">Test query</label>
            <div className="adm-input-row">
              <input
                id="admin-sandbox-query"
                type="text"
                className="org-input"
                value={testQuery}
                onChange={(e) => setTestQuery(e.target.value)}
                placeholder="Enter an SAP BRIM question to inspect the retrieved internal chunks"
              />
              <button type="submit" className="adm-btn adm-btn-primary" disabled={sandboxRunning || !testQuery.trim()}>
                {sandboxRunning ? (
                  <>
                    <RefreshCw size={16} aria-hidden="true" className="animate-spin" />
                    <span>Evaluating…</span>
                  </>
                ) : (
                  <>
                    <Eye size={16} aria-hidden="true" />
                    <span>Inspect chunks</span>
                  </>
                )}
              </button>
            </div>
          </div>

          <div className="adm-chip-row">
            <span className="adm-muted-label">Quick tests</span>
            {samplePrompts.map((p, i) => (
              <button
                key={i}
                type="button"
                className="adm-chip"
                title={p}
                onClick={() => {
                  setTestQuery(p);
                  handleRunSandbox(p);
                }}
              >
                {p.length > 40 ? p.substring(0, 40) + '…' : p}
              </button>
            ))}
          </div>

          <div className="adm-form-row">
            <div className="adm-inline-field">
              <label htmlFor="admin-sandbox-topk">Top chunks</label>
              <input
                id="admin-sandbox-topk"
                type="number"
                min={1}
                max={20}
                className="org-input adm-input-narrow"
                value={testTopK}
                onChange={(e) => setTestTopK(parseInt(e.target.value) || 5)}
              />
            </div>
            <label className="adm-check">
              <input type="checkbox" checked={includeWeb} onChange={(e) => setIncludeWeb(e.target.checked)} />
              <span>Simulate web fallback comparison</span>
            </label>
          </div>
        </form>
      </section>

      {sandboxError && (
        <p className="org-alert" role="alert">
          <AlertTriangle size={16} aria-hidden="true" />
          <span>{sandboxError}</span>
        </p>
      )}

      {sandboxResult && (
        <section className="adm-card" aria-labelledby="admin-sandbox-results">
          <h2 id="admin-sandbox-results" className="adm-section-title">
            Results
          </h2>
          <div className="adm-mini-stats">
            <div className="adm-mini-stat">
              <span className="adm-mini-label">Internal KB confidence</span>
              <strong className="adm-mini-value adm-text-brand">{sandboxResult.score_comparison?.kb_score_pct || '0%'}</strong>
              <span className="adm-mini-hint">
                Threshold: {sandboxResult.internal_confidence?.threshold} (
                {sandboxResult.internal_confidence?.passes_threshold ? 'PASSED' : 'FALLBACK'})
              </span>
            </div>
            <div className="adm-mini-stat">
              <span className="adm-mini-label">Winning evidence source</span>
              <span className="org-badge org-badge-active adm-mini-badge">
                {sandboxResult.evidence_selection?.selected_source || 'knowledge_base'}
              </span>
              <span className="adm-mini-hint">Score: {sandboxResult.score_comparison?.winning_score_pct}</span>
            </div>
            <div className="adm-mini-stat">
              <span className="adm-mini-label">Retrieved candidates</span>
              <strong className="adm-mini-value">{sandboxResult.retrieval_summary?.total_candidates_retrieved || 0}</strong>
              <span className="adm-mini-hint">
                Reranked to top {sandboxResult.retrieval_summary?.chunks_after_reranking || 0} chunks
              </span>
            </div>
          </div>

          <h3 className="adm-subsection-title">
            <Layers size={16} aria-hidden="true" /> Top retrieved chunks (hidden from regular users)
          </h3>
          <ol className="adm-chunk-list">
            {(sandboxResult.top_chunks || []).map((chunk: any, idx: number) => (
              <li key={idx} className="adm-chunk">
                <div className="adm-chunk-head">
                  <div className="adm-chunk-title">
                    <span className="adm-rank">{chunk.rank}</span>
                    <strong>{chunk.document_name}</strong>
                    {chunk.page_number && <span className="adm-tag">Page {chunk.page_number}</span>}
                    {chunk.section && <span className="adm-chunk-section">§ {chunk.section}</span>}
                  </div>
                  <div className="adm-chunk-scores adm-mono">
                    <span>
                      Hybrid: <strong>{chunk.hybrid_score}</strong>
                    </span>
                    <span className="adm-text-brand">Rerank: {chunk.rerank_score}</span>
                  </div>
                </div>
                <p className="adm-chunk-snippet">{chunk.snippet}</p>
              </li>
            ))}
          </ol>
        </section>
      )}
    </div>
  );
}
