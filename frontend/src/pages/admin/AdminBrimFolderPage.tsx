import { useRef, useState, type ReactElement } from 'react';
import { Link, Navigate, useParams } from 'react-router-dom';
import { AlertTriangle, ChevronRight, FileText, FolderOpen, Loader2, RefreshCw } from 'lucide-react';
import {
  apiBrimFolder,
  apiMoveDocumentCategory,
  type BrimCategoryId,
  type BrimFolder,
  type BrimFolderDocument,
} from '../../services/api';
import { AdminCardHeader } from '../../components/admin/shell/AdminCardHeader';
import { AdminTile } from '../../components/admin/shell/AdminTile';
import { notifyAdminDataChanged } from '../../components/admin/shell/adminEvents';
import { useRefreshSpinner } from '../../components/ui/useRefreshSpinner';
import { BrimCoverageBar } from '../../components/admin/brim/BrimCoverageBar';
import {
  BRIM_CATEGORY_IDS,
  BRIM_CATEGORY_NAMES,
  RESET_TO_AUTOMATIC,
  TOPIC_STATUS_BADGE,
  TOPIC_STATUS_LABELS,
  confidenceLabel,
  formatBytes,
  isBrimCategory,
  planMove,
  plural,
  sortTopicsForReview,
  type BrimLoad,
} from '../../components/admin/brim/brimFormat';
import { useBrimData } from '../../components/admin/brim/useBrimData';

const isBusy = (data: BrimFolder) => data.reclassify_running || data.queued > 0 || data.awaiting_classification > 0;

function StatusBadges({ doc }: { doc: BrimFolderDocument }) {
  const badges: ReactElement[] = [];
  if (doc.reason === 'not_chunked') {
    badges.push(
      <span key="nc" className="org-badge org-badge-warn">Not chunked</span>,
      <Link key="nc-link" to="/admin/documents" className="adm-link-btn">
        Process in Documents
      </Link>,
    );
  } else if (doc.category === 'unclassified' && doc.reason === 'weak_evidence') {
    badges.push(<span key="weak" className="org-badge">No BRIM evidence</span>);
  }
  if (doc.source === 'manual') badges.push(<span key="moved" className="org-badge org-badge-brand">Moved</span>);
  if (doc.duplicate_of) badges.push(<span key="dup" className="org-badge">Duplicate</span>);
  if (doc.awaiting_classification) badges.push(<span key="wait" className="org-badge org-badge-warn">Awaiting classification</span>);
  if (doc.state === 'failed') badges.push(<span key="failed" className="org-badge org-badge-danger">Classification failed</span>);

  // Visible explanations (not only in a title attribute, which keyboard and touch users cannot reach).
  const notes = [
    doc.duplicate_of ? 'Same file as another upload; its evidence is counted once.' : '',
    doc.state === 'failed' ? `Will be retried when its content changes or on Reclassify all${doc.last_error ? ` (${doc.last_error})` : ''}.` : '',
  ].filter(Boolean);
  if (!badges.length) return <span className="adm-muted-label">Automatic</span>;
  return (
    <span className="adm-badge-cell">
      <span className="adm-badge-row">{badges}</span>
      {notes.map((note) => (
        <small key={note} className="adm-badge-note">
          {note}
        </small>
      ))}
    </span>
  );
}

/** One BRIM folder. Unknown folder ids return to the BRIM overview. */
export function AdminBrimFolderPage({ initial }: { initial?: BrimLoad<BrimFolder> } = {}) {
  const { category } = useParams();
  if (!isBrimCategory(category)) return <Navigate to="/admin/brim" replace />;
  return <BrimFolderView key={category} category={category} initial={initial} />;
}

function BrimFolderView({ category, initial }: { category: BrimCategoryId; initial?: BrimLoad<BrimFolder> }) {
  const { state, refreshFailed, load, retry } = useBrimData(() => apiBrimFolder(category), initial, isBusy, category);
  const spinner = useRefreshSpinner();
  const [picked, setPicked] = useState<Record<string, string>>({});
  const [moving, setMoving] = useState<string | null>(null);
  const [moveError, setMoveError] = useState<string | null>(null);
  const [moveDone, setMoveDone] = useState<string | null>(null);
  const docsHeading = useRef<HTMLHeadingElement>(null);

  const data = state.status === 'ready' ? state.data : null;
  const folderName = data?.name ?? BRIM_CATEGORY_NAMES[category];
  const isUnclassified = category === 'unclassified';
  const working = Boolean(data && isBusy(data));

  const apply = async (doc: BrimFolderDocument, title: string) => {
    const plan = planMove(doc, picked[doc.id] ?? doc.category);
    if (plan.kind === 'none') return;
    setMoving(doc.id);
    setMoveError(null);
    setMoveDone(null);
    try {
      const result = await apiMoveDocumentCategory(doc.id, plan.kind === 'reset' ? null : plan.category);
      setPicked((current) => {
        const next = { ...current };
        delete next[doc.id];
        return next;
      });
      setMoveDone(
        result.category === category
          ? `“${title}” now stays in ${BRIM_CATEGORY_NAMES[result.category]}.`
          : `Moved “${title}” to ${BRIM_CATEGORY_NAMES[result.category]}.`,
      );
      docsHeading.current?.focus();
      notifyAdminDataChanged(); // this page reloads through its own subscription
    } catch (error) {
      setMoveError(error instanceof Error ? error.message : 'Could not move the document.');
      void load();
    } finally {
      setMoving(null);
    }
  };

  return (
    <div className="adm-stack adm-brim">
      <section className="adm-card" aria-labelledby="brim-folder-title">
        <nav className="adm-breadcrumb" aria-label="Breadcrumb">
          <Link to="/admin/brim">BRIM</Link>
          <ChevronRight size={14} aria-hidden="true" />
          <span aria-current="page">{folderName}</span>
        </nav>
        <AdminCardHeader
          title={folderName}
          titleId="brim-folder-title"
          description={
            isUnclassified
              ? 'Documents without enough BRIM evidence, and documents that have no chunks yet. Move a document to file it by hand.'
              : 'Documents filed here automatically from their content. Move a document if it belongs elsewhere; your choice is kept.'
          }
          actions={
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
          }
        />

        {state.status === 'error' ? (
          <div className="adm-state adm-state-error" role="alert">
            <span className="adm-state-icon" aria-hidden="true">
              <AlertTriangle size={22} />
            </span>
            <strong>{state.message}</strong>
            <button type="button" className="adm-btn adm-btn-sm" onClick={() => void retry()}>
              Retry
            </button>
          </div>
        ) : (
          <>
            <p className="adm-brim-progress" role="status">
              {working && (
                <>
                  <Loader2 size={14} aria-hidden="true" className="animate-spin" />
                  <span>Filing documents in the background.</span>
                </>
              )}
            </p>
            {data && data.awaiting_classification > 0 && (
              <p className="adm-brim-progress-detail">{`${plural(data.awaiting_classification, 'document')} awaiting classification`}</p>
            )}
            {refreshFailed && (
              <p className="adm-brim-stale">
                <AlertTriangle size={14} aria-hidden="true" /> The last refresh failed. Showing the previous figures.
              </p>
            )}
            <div className="adm-tiles">
              <AdminTile label="Documents" tone="brand" value={data ? data.documents.length : null} loading={!data} />
              <AdminTile label="Pages" value={data?.pages ?? null} loading={!data} />
              <AdminTile label="Knowledge chunks" value={data?.chunks ?? null} loading={!data} />
              <AdminTile label="Stored data" value={data?.size_bytes ?? null} loading={!data} format={formatBytes} />
              {!isUnclassified && (
                <AdminTile
                  label="Preliminary Topic Coverage"
                  tone={data?.coverage && data.coverage.percent > 0 ? 'success' : 'neutral'}
                  value={data?.coverage?.percent ?? null}
                  loading={!data}
                  format={(n) => `${n}%`}
                  hint="Keyword evidence, not verified knowledge"
                />
              )}
            </div>
          </>
        )}
      </section>

      {data && !isUnclassified && data.coverage && (
        <section className="adm-card" aria-labelledby="brim-topics-title">
          <h2 id="brim-topics-title" className="adm-section-title">
            Preliminary Topic Coverage
          </h2>
          <p className="adm-folder-note">
            Keyword evidence, not verified knowledge. Evidence is counted across the whole library, once per file.{' '}
            <strong>Matching evidence</strong>: at least the minimum number of matching chunks, including one from an official SAP or
            partner source. <strong>Requires verification</strong>: enough matches, but only from unreviewed or self-authored
            documents.
          </p>
          <div className="adm-topic-summary">
            <BrimCoverageBar coverage={data.coverage} />
          </div>
          <ul className="adm-topic-list">
            {sortTopicsForReview(data.topics).map((topic) => (
              <li key={topic.id} className="adm-topic-row">
                <span className="adm-topic-label">{topic.label}</span>
                <span className={TOPIC_STATUS_BADGE[topic.status]}>{TOPIC_STATUS_LABELS[topic.status]}</span>
                <span className="adm-topic-count">
                  {`${plural(topic.matched_chunks, 'chunk')} · ${topic.authoritative_chunks.toLocaleString()} authoritative`}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="adm-card" aria-labelledby="brim-docs-title">
        <h2 id="brim-docs-title" ref={docsHeading} tabIndex={-1} className="adm-section-title adm-focus-target">
          Documents
        </h2>
        <p className="sr-only" role="status">
          {moveDone}
        </p>
        {moveDone && <p className="org-notice">{moveDone}</p>}
        {moveError && (
          <p className="org-alert" role="alert">
            <AlertTriangle size={16} aria-hidden="true" />
            <span>{moveError}</span>
          </p>
        )}
        {!data ? (
          state.status === 'error' ? null : (
            <div className="adm-skeleton-list" aria-label="Loading">
              <span className="adm-skeleton" />
              <span className="adm-skeleton" />
            </div>
          )
        ) : data.documents.length === 0 ? (
          <div className="adm-state">
            <span className="adm-state-icon" aria-hidden="true">
              <FolderOpen size={22} />
            </span>
            <strong>No documents in this folder yet.</strong>
            <span>Documents appear here automatically after they are uploaded and processed.</span>
          </div>
        ) : (
          <div className="org-table-wrap">
            <table className="org-table">
              <caption className="sr-only">{`Documents in ${folderName}`}</caption>
              <thead>
                <tr>
                  <th scope="col">Document</th>
                  <th scope="col">Pages</th>
                  <th scope="col">Chunks</th>
                  <th scope="col">Size</th>
                  <th scope="col">Confidence</th>
                  <th scope="col">Status</th>
                  <th scope="col">Folder</th>
                </tr>
              </thead>
              <tbody>
                {data.documents.map((doc) => {
                  const title = doc.title || doc.filename;
                  const choice = picked[doc.id] ?? doc.category;
                  const plan = planMove(doc, choice);
                  const notChunked = doc.reason === 'not_chunked';
                  const rowBusy = moving === doc.id;
                  return (
                    <tr key={doc.id}>
                      <td>
                        <span className="adm-file-cell">
                          <FileText size={15} aria-hidden="true" className="adm-file-icon" />
                          <span className="adm-min-0">
                            <strong className="adm-truncate">{title}</strong>
                            {title !== doc.filename && <small className="adm-truncate">{doc.filename}</small>}
                            {doc.secondary_modules.length > 0 && <small>{`Also: ${doc.secondary_modules.join(', ')}`}</small>}
                          </span>
                        </span>
                      </td>
                      <td>{doc.pages.toLocaleString()}</td>
                      <td>{doc.chunks.toLocaleString()}</td>
                      <td>{formatBytes(doc.size_bytes)}</td>
                      <td>{confidenceLabel(doc.confidence) ?? '—'}</td>
                      <td>
                        <StatusBadges doc={doc} />
                      </td>
                      <td>
                        <span className="adm-move-cell">
                          <select
                            className="org-select org-select-sm adm-move-select"
                            aria-label={`Folder for ${title}`}
                            value={choice}
                            disabled={notChunked || rowBusy}
                            title={notChunked ? 'Documents without chunks stay in Unclassified until they are processed.' : undefined}
                            onChange={(event) => setPicked((current) => ({ ...current, [doc.id]: event.target.value }))}
                          >
                            {BRIM_CATEGORY_IDS.map((id) => (
                              <option key={id} value={id}>
                                {BRIM_CATEGORY_NAMES[id]}
                              </option>
                            ))}
                            {doc.source === 'manual' && doc.auto_category && (
                              <option value={RESET_TO_AUTOMATIC}>{`Reset to automatic (${BRIM_CATEGORY_NAMES[doc.auto_category]})`}</option>
                            )}
                          </select>
                          <button
                            type="button"
                            className="adm-btn adm-btn-sm"
                            disabled={plan.kind === 'none' || notChunked || moving !== null}
                            aria-label={`Move ${title} to the selected folder`}
                            onClick={() => void apply(doc, title)}
                          >
                            {rowBusy && <Loader2 size={13} aria-hidden="true" className="animate-spin" />}
                            {plan.kind === 'reset' ? 'Reset' : 'Move'}
                          </button>
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
