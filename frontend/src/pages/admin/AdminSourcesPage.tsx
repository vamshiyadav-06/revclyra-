import { useEffect, useEffectEvent, useState } from 'react';
import { CheckCircle2, FileText, Play, RefreshCw, Search, X } from 'lucide-react';
import { apiGetRAGInspectionDocuments, apiTriggerIngest } from '../../services/api';
import { AdminCardHeader } from '../../components/admin/shell/AdminCardHeader';
import { AdminTile } from '../../components/admin/shell/AdminTile';
import { useRefreshSpinner } from '../../components/ui/useRefreshSpinner';

interface InspectionDoc {
  document_id: string | null;
  title: string;
  filename: string;
  file_size_mb: number;
  file_path: string;
  page_count: number;
  chunk_count: number;
  embedded_count: number;
  embedding_coverage: number;
  is_indexed: boolean;
  status: string;
  file_hash: string | null;
}

/** Knowledge sources inspector (moved from the former AdminDashboard "Sources" tab; same API calls). */
export function AdminSourcesPage() {
  const [sourcesLoading, setSourcesLoading] = useState(true); // the list loads on mount
  const sourcesSpinner = useRefreshSpinner();
  const [sourcesData, setSourcesData] = useState<{
    summary: any;
    documents: InspectionDoc[];
  } | null>(null);
  const [sourcesError, setSourcesError] = useState<string | null>(null);
  const [sourcesSearch, setSourcesSearch] = useState('');
  const [ingestTriggering, setIngestTriggering] = useState(false);
  const [ingestNotice, setIngestNotice] = useState<string | null>(null);

  // State is only set when the request settles, never synchronously inside the effect that loads it.
  const fetchSources = () => apiGetRAGInspectionDocuments()
    .then(
      (data) => {
        setSourcesData(data);
        setSourcesError(null);
      },
      (err: unknown) => {
        console.error('Failed to load internal sources:', err);
        setSourcesError(err instanceof Error && err.message ? err.message : 'Could not load the knowledge sources.');
      },
    )
    .finally(() => setSourcesLoading(false));

  // User-started reloads show the loading state again.
  const reloadSources = () => {
    setSourcesLoading(true);
    return fetchSources();
  };

  const loadSources = useEffectEvent(() => {
    void fetchSources();
  });
  useEffect(() => {
    loadSources();
  }, []);

  const handleTriggerIngest = async () => {
    setIngestTriggering(true);
    setIngestNotice(null);
    try {
      const result = await apiTriggerIngest();
      setIngestNotice(`Ingestion completed: ${result.message || 'Knowledge base updated.'}`);
      void reloadSources();
    } catch (err: any) {
      setIngestNotice(`Ingestion error: ${err.message || 'Operation failed'}`);
    } finally {
      setIngestTriggering(false);
    }
  };

  const filteredSources = (sourcesData?.documents || []).filter((doc) => {
    if (!sourcesSearch.trim()) return true;
    const query = sourcesSearch.toLowerCase();
    return (
      doc.filename.toLowerCase().includes(query) ||
      doc.title.toLowerCase().includes(query) ||
      (doc.file_path && doc.file_path.toLowerCase().includes(query))
    );
  });

  const summary = sourcesData?.summary;
  const summaryLoading = !summary && sourcesLoading;
  const summaryFailed = !summary && !sourcesLoading && Boolean(sourcesError);

  return (
    <section className="adm-card" aria-labelledby="admin-sources-title">
      <AdminCardHeader
        title="Sources & repository"
        titleId="admin-sources-title"
        description="Authoritative internal documents, chunk distribution and vector coverage. Visible to administrators only."
        actions={
          <>
            <button
              type="button"
              className="adm-btn"
              onClick={() => { sourcesSpinner.start(); void reloadSources().finally(sourcesSpinner.stop); }}
              disabled={sourcesLoading || sourcesSpinner.spinning}
            >
              <RefreshCw size={16} aria-hidden="true" className={sourcesLoading || sourcesSpinner.spinning ? 'animate-spin' : ''} />
              Refresh
            </button>
            <button type="button" className="adm-btn adm-btn-primary" onClick={handleTriggerIngest} disabled={ingestTriggering}>
              <Play size={16} aria-hidden="true" className="fill-current" />
              {ingestTriggering ? 'Running ingestion…' : 'Trigger ingestion pipeline'}
            </button>
          </>
        }
      />

      {ingestNotice && (
        <p className={ingestNotice.startsWith('Ingestion error') ? 'org-alert' : 'org-notice'} role="status">
          <span className="adm-grow">{ingestNotice}</span>
          <button type="button" aria-label="Dismiss notice" onClick={() => setIngestNotice(null)} className="adm-icon-btn adm-icon-btn-sm">
            <X size={14} aria-hidden="true" />
          </button>
        </p>
      )}

      {sourcesError && (
        <p className="org-alert" role="alert">
          {sourcesError}
        </p>
      )}

      <div className="adm-tiles">
        <AdminTile
          label="Total discovered"
          tone="neutral"
          value={summary ? summary.total_files_discovered : null}
          loading={summaryLoading}
          error={summaryFailed}
          hint="Files in knowledge_base"
        />
        <AdminTile
          label="Indexed sources"
          tone="success"
          value={summary ? summary.source_files_indexed : null}
          loading={summaryLoading}
          error={summaryFailed}
          hint="Fully chunked and vectorised"
        />
        <AdminTile
          label="Total chunks"
          tone="brand"
          value={summary ? summary.total_chunks : null}
          loading={summaryLoading}
          error={summaryFailed}
          hint="Semantic document chunks"
        />
        <AdminTile
          label="Vector coverage"
          tone="violet"
          value={summary ? Math.round((summary.overall_embedding_coverage || 0) * 100) : null}
          format={(value) => `${value}%`}
          loading={summaryLoading}
          error={summaryFailed}
          hint={summary?.embedding_model}
        />
      </div>

      <div className="org-toolbar adm-toolbar">
        <div className="org-search">
          <Search size={16} aria-hidden="true" />
          <label htmlFor="admin-sources-search" className="visually-hidden">
            Search internal knowledge files by filename, title, or path
          </label>
          <input
            id="admin-sources-search"
            type="search"
            value={sourcesSearch}
            onChange={(e) => setSourcesSearch(e.target.value)}
            placeholder="Search by filename, title or path"
          />
        </div>
        {sourcesData && (
          <span className="org-result-count" role="status">
            {filteredSources.length} of {sourcesData.documents.length} files
          </span>
        )}
      </div>

      <div className="org-table-wrap">
        <table className="org-table">
          <thead>
            <tr>
              <th scope="col">Document title &amp; filename</th>
              <th scope="col" className="num">Size</th>
              <th scope="col" className="num">Chunks</th>
              <th scope="col" className="num">Embeddings</th>
              <th scope="col">Coverage</th>
              <th scope="col">Status</th>
            </tr>
          </thead>
          <tbody>
            {sourcesLoading && !sourcesData ? (
              <tr>
                <td colSpan={6}>
                  <div className="adm-state adm-state-inline" role="status">
                    <RefreshCw size={18} aria-hidden="true" className="animate-spin" />
                    <span>Scanning knowledge base files…</span>
                  </div>
                </td>
              </tr>
            ) : filteredSources.length === 0 ? (
              <tr>
                <td colSpan={6}>
                  <div className="adm-state adm-state-inline">
                    <span>
                      {sourcesSearch.trim()
                        ? 'No internal knowledge source files match your filter.'
                        : sourcesError
                          ? 'Sources could not be loaded.'
                          : 'No source files were discovered.'}
                    </span>
                  </div>
                </td>
              </tr>
            ) : (
              filteredSources.map((doc, idx) => (
                <tr key={idx}>
                  <td>
                    <div className="adm-file-cell">
                      <FileText size={16} aria-hidden="true" className="adm-file-icon" />
                      <div className="adm-min-0">
                        <strong className="adm-truncate">{doc.title}</strong>
                        <small className="adm-mono adm-truncate">{doc.filename}</small>
                      </div>
                    </div>
                  </td>
                  <td className="num adm-mono">{doc.file_size_mb} MB</td>
                  <td className="num adm-mono">{doc.chunk_count}</td>
                  <td className="num adm-mono">{doc.embedded_count}</td>
                  <td>
                    <div className="adm-coverage">
                      <span className="adm-coverage-track" aria-hidden="true">
                        <span className="adm-coverage-fill" style={{ width: `${Math.round(doc.embedding_coverage * 100)}%` }} />
                      </span>
                      <span className="adm-mono">{Math.round(doc.embedding_coverage * 100)}%</span>
                    </div>
                  </td>
                  <td>
                    {doc.is_indexed ? (
                      <span className="org-badge org-badge-active">
                        <CheckCircle2 size={12} aria-hidden="true" /> Indexed
                      </span>
                    ) : (
                      <span className="org-badge">Pending ingestion</span>
                    )}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
