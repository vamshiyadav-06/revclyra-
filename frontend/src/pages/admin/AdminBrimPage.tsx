import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, ChevronRight, Folder, FolderSearch, Loader2, RefreshCw, RotateCcw } from 'lucide-react';
import { apiBrimCategories, apiReclassifyBrim, type BrimSummary } from '../../services/api';
import { AdminCardHeader } from '../../components/admin/shell/AdminCardHeader';
import { AdminTile } from '../../components/admin/shell/AdminTile';
import { useRefreshSpinner } from '../../components/ui/useRefreshSpinner';
import { BrimCoverageBar } from '../../components/admin/brim/BrimCoverageBar';
import { formatBytes, plural, type BrimLoad } from '../../components/admin/brim/brimFormat';
import { useBrimData } from '../../components/admin/brim/useBrimData';

const isBusy = (data: BrimSummary) => data.reclassify_running || data.queued > 0 || data.totals.awaiting_classification > 0;

/**
 * BRIM knowledge folders (Super Admin, Knowledge & AI). Documents are filed into eight folders automatically from
 * their content; the coverage figures are Preliminary Topic Coverage (keyword evidence, not verified knowledge).
 */
export function AdminBrimPage({ initial }: { initial?: BrimLoad<BrimSummary> } = {}) {
  const { state, refreshFailed, load, retry } = useBrimData(apiBrimCategories, initial, isBusy, 'brim');
  const spinner = useRefreshSpinner();
  const [confirming, setConfirming] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [result, setResult] = useState<{ tone: 'ok' | 'error'; text: string } | null>(null);
  const reclassifyButton = useRef<HTMLButtonElement>(null);
  const confirmButton = useRef<HTMLButtonElement>(null);

  const data = state.status === 'ready' ? state.data : null;
  const running = Boolean(data?.reclassify_running);
  const working = Boolean(data && isBusy(data));

  useEffect(() => {
    if (confirming) confirmButton.current?.focus();
  }, [confirming]);

  const closeConfirm = () => {
    setConfirming(false);
    reclassifyButton.current?.focus();
  };

  const reclassify = async () => {
    setSubmitting(true);
    setResult(null);
    try {
      const response = await apiReclassifyBrim();
      setResult({ tone: 'ok', text: `Queued ${plural(response.queued, 'document')} for classification. Folders update as they are filed.` });
      closeConfirm();
      await load();
    } catch (error) {
      setResult({ tone: 'error', text: error instanceof Error ? error.message : 'Could not start reclassification.' });
    } finally {
      setSubmitting(false);
    }
  };

  const progress = data
    ? [
        running ? 'Reclassification running' : '',
        data.queued > 0 ? `${data.queued.toLocaleString()} queued` : '',
        data.totals.awaiting_classification > 0 ? `${plural(data.totals.awaiting_classification, 'document')} awaiting classification` : '',
      ]
        .filter(Boolean)
        .join(' · ')
    : '';

  return (
    <div className="adm-stack adm-brim">
      <section className="adm-card" aria-labelledby="brim-title">
        <AdminCardHeader
          title="BRIM knowledge"
          titleId="brim-title"
          description="Uploaded documents are filed into the eight SAP BRIM folders automatically, from the text of their chunks. Open a folder to see its documents and topic evidence."
          actions={
            <>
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
              <button
                ref={reclassifyButton}
                type="button"
                className="adm-btn"
                disabled={running || submitting || !data}
                aria-expanded={confirming}
                aria-controls={confirming ? 'brim-reclassify-confirm' : undefined}
                onClick={() => setConfirming(true)}
              >
                <RotateCcw size={16} aria-hidden="true" /> Reclassify all
              </button>
            </>
          }
        />

        {confirming && (
          <div id="brim-reclassify-confirm" className="adm-inline-panel adm-confirm" role="group" aria-label="Confirm reclassification">
            <p>
              Reclassify every document? Filing runs in the background and can take a few minutes. Documents you moved by hand stay where you put them.
            </p>
            <div className="adm-card-actions">
              <button
                ref={confirmButton}
                type="button"
                className="adm-btn adm-btn-sm adm-btn-primary"
                disabled={submitting || running}
                onClick={() => void reclassify()}
              >
                {submitting && <Loader2 size={14} aria-hidden="true" className="animate-spin" />} Reclassify all
              </button>
              <button type="button" className="adm-btn adm-btn-sm" disabled={submitting} onClick={closeConfirm}>
                Cancel
              </button>
            </div>
          </div>
        )}

        {result && (result.tone === 'error' || working) && (
          <p className={result.tone === 'ok' ? 'org-notice' : 'org-alert'} role={result.tone === 'ok' ? 'status' : 'alert'}>
            {result.tone === 'error' && <AlertTriangle size={16} aria-hidden="true" />}
            <span>{result.text}</span>
          </p>
        )}

        {/* The live region holds a fixed sentence; the changing counts sit beside it, so polls are not re-announced. */}
        <p className="adm-brim-progress" role="status">
          {working && (
            <>
              <Loader2 size={14} aria-hidden="true" className="animate-spin" />
              <span>Filing documents in the background.</span>
            </>
          )}
        </p>
        {working && progress && <p className="adm-brim-progress-detail">{progress}</p>}
        {refreshFailed && (
          <p className="adm-brim-stale">
            <AlertTriangle size={14} aria-hidden="true" /> The last refresh failed. Showing the previous figures.
          </p>
        )}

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
          <div className="adm-tiles">
            <AdminTile label="Documents" tone="brand" value={data?.totals.documents ?? null} loading={!data} hint="In all eight folders" />
            <AdminTile label="Knowledge chunks" value={data?.totals.chunks ?? null} loading={!data} hint="Searchable passages" />
            <AdminTile label="Pages" value={data?.totals.pages ?? null} loading={!data} />
            <AdminTile label="Stored data" value={data?.totals.size_bytes ?? null} loading={!data} format={formatBytes} hint="Original files" />
            <AdminTile
              label="Preliminary Topic Coverage"
              tone={data && data.totals.preliminary_coverage_percent > 0 ? 'success' : 'neutral'}
              value={data?.totals.preliminary_coverage_percent ?? null}
              loading={!data}
              format={(n) => `${n}%`}
              hint="Keyword evidence, not verified knowledge"
            />
          </div>
        )}
      </section>

      <section className="adm-card" aria-labelledby="brim-folders-title">
        <h2 id="brim-folders-title" className="adm-section-title">
          Folders
        </h2>
        <p className="adm-folder-note">
          <strong>Preliminary Topic Coverage</strong> shows which checklist topics have matching keyword evidence in the library. It is
          not a measure of verified or complete knowledge.
        </p>
        {!data ? (
          state.status === 'error' ? null : (
            <div className="adm-skeleton-list" aria-label="Loading">
              <span className="adm-skeleton" />
              <span className="adm-skeleton" />
              <span className="adm-skeleton" />
            </div>
          )
        ) : (
          <ul className="adm-folder-list">
            {data.categories.map((folder) => (
              <li key={folder.id}>
                <Link to={`/admin/brim/${folder.id}`} className="adm-folder-row">
                  <span className="adm-folder-icon" aria-hidden="true">
                    {folder.id === 'unclassified' ? <FolderSearch size={18} /> : <Folder size={18} />}
                  </span>
                  <span className="adm-folder-main">
                    <strong>{folder.name}</strong>
                    <small>
                      {[
                        plural(folder.documents, 'document'),
                        plural(folder.chunks, 'chunk'),
                        plural(folder.pages, 'page'),
                        formatBytes(folder.size_bytes),
                      ].join(' · ')}
                    </small>
                  </span>
                  <span className="adm-folder-side">
                    {folder.coverage ? (
                      <BrimCoverageBar coverage={folder.coverage} />
                    ) : (
                      <span className="adm-folder-review">{`${folder.documents.toLocaleString()} need review`}</span>
                    )}
                  </span>
                  <ChevronRight size={16} aria-hidden="true" className="adm-folder-chevron" />
                </Link>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
