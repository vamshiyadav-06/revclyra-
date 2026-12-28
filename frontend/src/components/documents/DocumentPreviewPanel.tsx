import { useState, type ReactNode } from 'react';
import { AlertCircle, Download, FileText, Loader2, RotateCw, X } from 'lucide-react';
import type { GeneratedDocument } from '../../types';
import { apiDownloadDocumentPreview, apiDownloadGeneratedFile } from '../../services/api';
import { PdfViewer } from './PdfViewer';
import { isPreviewInProgress, isPreviewable, originalDownloadLabel, previewPdfName, previewStatusText } from './previewModel';

interface Props {
  document: GeneratedDocument;
  /** Every previewable document of the conversation, for switching between them. */
  documents: GeneratedDocument[];
  onSelect: (fileId: string) => void;
  onClose: () => void;
  onRetry: (fileId: string) => Promise<void>;
  /** Replaced in tests; the real viewer loads PDF.js. */
  renderViewer?: (fileId: string) => ReactNode;
}

const actionButton =
  'inline-flex items-center gap-1.5 h-8 px-2.5 rounded-lg border border-divider bg-panel text-xs font-medium text-ink hover:border-orange-400 dark:hover:border-orange-500/60 disabled:opacity-50 disabled:pointer-events-none transition cursor-pointer';

/** The right-hand document workspace: header with downloads and close, then the PDF or its status. */
export function DocumentPreviewPanel({ document: doc, documents, onSelect, onClose, onRetry, renderViewer }: Props) {
  const [busy, setBusy] = useState<'original' | 'pdf' | 'retry' | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const run = async (kind: 'original' | 'pdf' | 'retry', action: () => Promise<void>) => {
    setBusy(kind);
    setActionError(null);
    try {
      await action();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Something went wrong. Please try again.');
    } finally {
      setBusy(null);
    }
  };

  const previewable = documents.filter(isPreviewable);
  const ready = doc.available && doc.preview.status === 'ready';

  let body: ReactNode;
  if (!doc.available) {
    body = <PanelMessage icon="error" title="This document is no longer available." detail="Ask for it again to get a new copy." />;
  } else if (isPreviewInProgress(doc)) {
    body = <PanelMessage icon="busy" title="Preparing the preview…" detail="You can keep chatting; the preview opens here when it is ready." />;
  } else if (doc.preview.status === 'failed') {
    body = (
      <PanelMessage icon="error" title={doc.preview.error || 'The preview could not be created.'}>
        {doc.preview.can_retry && (
          <button type="button" className={actionButton} disabled={busy !== null} onClick={() => void run('retry', () => onRetry(doc.id))}>
            {busy === 'retry' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RotateCw className="w-3.5 h-3.5" />}
            <span className="text-xs">Try again</span>
          </button>
        )}
      </PanelMessage>
    );
  } else if (doc.preview.status === 'not_applicable') {
    body = <PanelMessage icon="info" title="This file type has no preview." detail="Download it to open it." />;
  } else {
    body = renderViewer ? renderViewer(doc.id) : <PdfViewer key={doc.id} fileId={doc.id} />;
  }

  return (
    <section aria-label="Document preview" className="flex flex-col h-full min-h-0 min-w-0 bg-canvas">
      <header className="flex items-start gap-2 px-3 py-2.5 border-b border-divider">
        <span className="mt-0.5 w-8 h-8 shrink-0 rounded-lg bg-orange-500/10 text-accent-text border border-orange-500/25 flex items-center justify-center">
          <FileText className="w-4 h-4" />
        </span>
        <div className="min-w-0 flex-1">
          {previewable.length > 1 ? (
            <select
              aria-label="Document"
              value={doc.id}
              onChange={(event) => onSelect(event.target.value)}
              className="max-w-full truncate bg-transparent text-sm font-semibold text-ink border-0 p-0 pr-5 focus:ring-0 cursor-pointer"
            >
              {previewable.map((item) => <option key={item.id} value={item.id}>{item.filename}</option>)}
            </select>
          ) : (
            <h2 className="text-sm font-semibold text-ink truncate" title={doc.filename}>{doc.filename}</h2>
          )}
          <p className="text-[11px] text-secondary">{previewStatusText(doc)}</p>
        </div>
        <button type="button" onClick={onClose} title="Close preview" aria-label="Close preview" className="w-8 h-8 shrink-0 inline-flex items-center justify-center rounded-lg text-secondary hover:text-ink hover:bg-hover cursor-pointer">
          <X className="w-4 h-4" />
        </button>
      </header>
      <div className="flex flex-wrap items-center gap-2 px-3 py-2 border-b border-divider">
        <button
          type="button"
          className={actionButton}
          disabled={!doc.available || busy !== null}
          onClick={() => void run('original', () => apiDownloadGeneratedFile(doc.id, doc.filename))}
        >
          {busy === 'original' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Download className="w-3.5 h-3.5" />}
          <span className="text-xs">{originalDownloadLabel(doc)}</span>
        </button>
        {doc.format !== 'pdf' && (
          <button
            type="button"
            className={actionButton}
            disabled={!ready || busy !== null}
            onClick={() => void run('pdf', () => apiDownloadDocumentPreview(doc.id, previewPdfName(doc.filename)))}
          >
            {busy === 'pdf' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Download className="w-3.5 h-3.5" />}
            <span className="text-xs">Download PDF</span>
          </button>
        )}
        {actionError && <span role="alert" className="text-[11px] text-error">{actionError}</span>}
      </div>
      {body}
    </section>
  );
}

function PanelMessage({ icon, title, detail, children }: { icon: 'busy' | 'error' | 'info'; title: string; detail?: string; children?: ReactNode }) {
  return (
    <div className="flex-1 flex flex-col items-center justify-center gap-3 px-6 text-center" role={icon === 'error' ? 'alert' : 'status'}>
      {icon === 'busy'
        ? <Loader2 className="w-6 h-6 animate-spin text-accent-text" />
        : <AlertCircle className={`w-6 h-6 ${icon === 'error' ? 'text-error' : 'text-secondary'}`} />}
      <p className="text-sm text-ink">{title}</p>
      {detail && <p className="text-xs text-secondary max-w-xs">{detail}</p>}
      {children}
    </div>
  );
}
