import { useState } from 'react';
import { Download, Eye, File as FileIcon, FileCode, FileSpreadsheet, FileText, Loader2, Presentation } from 'lucide-react';
import { apiDownloadGeneratedFile } from '../../services/api';
import { useDocumentPreview } from '../documents/previewContext';
import { isPreviewInProgress, isPreviewReady, isPreviewable, previewStatusText } from '../documents/previewModel';

const fileIcon = (filename: string) => {
  const ext = filename.split('.').pop()?.toLowerCase();
  if (ext === 'xlsx' || ext === 'csv') return <FileSpreadsheet className="w-4 h-4" />;
  if (ext === 'pptx') return <Presentation className="w-4 h-4" />;
  if (ext === 'pdf' || ext === 'docx' || ext === 'txt') return <FileText className="w-4 h-4" />;
  if (ext === 'html' || ext === 'md') return <FileCode className="w-4 h-4" />;
  return <FileIcon className="w-4 h-4" />;
};

/**
 * A card for a generated document. The file is fetched with the user's login, not a public link. Inside the
 * chat page (DocumentPreviewContext) a previewable document also offers "Preview", which opens the side panel.
 */
export function GeneratedFileLink({ fileId, filename }: { fileId: string; filename: string }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const preview = useDocumentPreview();
  const doc = preview?.documents[fileId];
  const previewable = doc !== undefined && doc.available && isPreviewable(doc);
  const showing = preview?.openId === fileId;

  const download = async () => {
    setBusy(true);
    setError(null);
    try {
      await apiDownloadGeneratedFile(fileId, filename);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'The file could not be downloaded.');
    } finally {
      setBusy(false);
    }
  };

  const status = busy ? 'Preparing download…' : doc && previewable ? previewStatusText(doc) : 'Click to download';

  return (
    <span className="inline-flex flex-col gap-1 my-1 align-middle max-w-full">
      <span className="inline-flex items-stretch max-w-full rounded-xl border border-divider bg-panel hover:border-orange-400 dark:hover:border-orange-500/60 transition">
        <button
          type="button"
          onClick={() => void download()}
          disabled={busy}
          title={`Download ${filename}`}
          className="inline-flex flex-1 items-center gap-3 min-w-0 px-3 py-2 text-left cursor-pointer disabled:opacity-70 rounded-xl"
        >
          <span className="w-9 h-9 rounded-lg bg-orange-500/10 text-accent-text flex items-center justify-center border border-orange-500/25 shrink-0">
            {fileIcon(filename)}
          </span>
          <span className="flex flex-col min-w-0">
            <span className="text-sm font-semibold text-ink truncate">{filename}</span>
            <span className="text-[11px] text-secondary">{status}</span>
          </span>
          {busy ? (
            <Loader2 className="w-4 h-4 text-accent-text animate-spin shrink-0" />
          ) : (
            <Download className="w-4 h-4 text-secondary shrink-0" />
          )}
        </button>
        {preview && doc && previewable && (
          <button
            type="button"
            onClick={() => preview.openPreview(fileId)}
            title={`Preview ${filename}`}
            aria-label={`Preview ${filename}`}
            aria-pressed={showing}
            className={`inline-flex shrink-0 items-center gap-1.5 px-3 border-l border-divider font-medium cursor-pointer rounded-r-xl transition ${
              showing ? 'text-accent-text bg-orange-500/10' : 'text-secondary hover:text-ink hover:bg-hover'
            }`}
          >
            {isPreviewInProgress(doc) ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Eye className="w-3.5 h-3.5" />}
            <span className="text-xs">{isPreviewReady(doc) ? 'Preview' : isPreviewInProgress(doc) ? 'Preparing' : 'Details'}</span>
          </button>
        )}
      </span>
      {error && <span role="alert" className="text-[11px] text-error">{error}</span>}
    </span>
  );
}
