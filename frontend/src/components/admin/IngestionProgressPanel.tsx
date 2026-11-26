import React from 'react';
import { Pause, Play, Square, Terminal, UploadCloud } from 'lucide-react';
import type { ProcessingProgress } from '../../types';

/**
 * Live ingestion-queue panel of the Super Admin "Documents & ingestion" page: overall and per-document progress,
 * Pause / Resume / Cancel, adding new uploads to the running job, worker and throttling notes, and live logs.
 */

export const formatDuration = (seconds?: number | null): string | null => {
  if (seconds === null || seconds === undefined || seconds < 0) return null;
  if (seconds < 60) return `${Math.max(1, Math.round(seconds))}s`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return `${hours} h ${minutes % 60} min`;
};

export const THROTTLE_TEXT: Record<string, string> = {
  LOW_MEMORY: 'Free memory is low, so one document is processed at a time.',
  HIGH_CPU: 'The server CPU is busy, so one document is processed at a time.',
  CHAT_BUSY: 'Pausing briefly between pages while chat answers are generated.',
};

export const shouldShowIngestionPanel = (progress: ProcessingProgress): boolean =>
  Boolean((progress.is_processing || progress.is_paused || (progress.total_selected > 0 && progress.overall_progress_pct < 100 && progress.job_status !== 'cancelled')));

export interface IngestionProgressPanelProps {
  progress: ProcessingProgress;
  isProcessingAction: boolean;
  confirmCancel: boolean;
  showLogsDrawer: boolean;
  setShowLogsDrawer: (show: boolean) => void;
  runQueueControl: (action: 'pause' | 'resume' | 'cancel') => Promise<void>;
  handleCancelClick: () => void;
  handleQueueNewUploads: () => void;
}

export const IngestionProgressPanel: React.FC<IngestionProgressPanelProps> = ({
  progress,
  isProcessingAction,
  confirmCancel,
  showLogsDrawer,
  setShowLogsDrawer,
  runQueueControl,
  handleCancelClick,
  handleQueueNewUploads,
}) => (
    <div className="rounded-2xl bg-gradient-to-br from-orange-500/10 via-amber-500/5 to-transparent border border-orange-500/30 dark:border-orange-500/20 p-5 shadow-sm space-y-4">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <span className="relative flex h-3 w-3">
            {!progress.is_paused && (
              <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-orange-400 opacity-75"></span>
            )}
            <span className={`relative inline-flex rounded-full h-3 w-3 ${progress.is_paused ? 'bg-slate-400' : 'bg-orange-500'}`}></span>
          </span>
          <div>
            <h3 className="text-sm font-bold text-slate-900 dark:text-white flex items-center gap-2">
              {progress.is_paused ? 'Processing paused' : 'Live Processing Pipeline Active'}
              <span className="text-xs px-2 py-0.5 rounded-full bg-orange-500/20 text-orange-600 dark:text-orange-400 font-semibold">
                {progress.overall_progress_pct}% Completed
              </span>
            </h3>
            <p className="text-xs text-slate-600 dark:text-zinc-400 mt-0.5">
              Current stage: <strong className="text-orange-600 dark:text-orange-400">{progress.current_stage}</strong>
              {progress.current_document_name && (
                <span className="ml-2 font-mono text-[11px] text-slate-500 dark:text-zinc-400 bg-white/60 dark:bg-zinc-800/60 px-1.5 py-0.5 rounded">
                  ({progress.current_document_name})
                </span>
              )}
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {progress.is_paused ? (
            <button
              type="button"
              onClick={() => void runQueueControl('resume')}
              disabled={isProcessingAction}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-lg bg-orange-500 !text-[color:var(--on-orange)] hover:bg-orange-600 transition disabled:opacity-50"
              title="Continue from the saved checkpoints"
            >
              <Play size={13} className="fill-current" />
              Resume
            </button>
          ) : (
            <button
              type="button"
              onClick={() => void runQueueControl('pause')}
              disabled={isProcessingAction}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-lg bg-white/80 dark:bg-zinc-800/80 border border-slate-300 dark:border-zinc-700 hover:bg-white dark:hover:bg-zinc-800 transition disabled:opacity-50"
              title="Stop after the current page segment; Resume continues where it stopped"
            >
              <Pause size={13} />
              Pause
            </button>
          )}
          <button
            type="button"
            onClick={handleCancelClick}
            disabled={isProcessingAction}
            className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-lg border transition disabled:opacity-50 ${
              confirmCancel
                ? 'bg-rose-600 border-rose-600 !text-white hover:bg-rose-700'
                : 'bg-white/80 dark:bg-zinc-800/80 border-slate-300 dark:border-zinc-700 !text-rose-600 dark:!text-rose-400 hover:bg-white dark:hover:bg-zinc-800'
            }`}
            title="Stop this run; documents not yet finished keep their previous state"
          >
            <Square size={12} />
            {confirmCancel ? 'Click again to cancel the run' : 'Cancel'}
          </button>
          <button
            type="button"
            onClick={handleQueueNewUploads}
            disabled={isProcessingAction}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-lg bg-white/80 dark:bg-zinc-800/80 border border-slate-300 dark:border-zinc-700 hover:bg-white dark:hover:bg-zinc-800 transition disabled:opacity-50"
            title="Add documents uploaded since this run started"
          >
            <UploadCloud size={13} />
            Add new uploads
          </button>
          <button
            onClick={() => setShowLogsDrawer(!showLogsDrawer)}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-lg bg-white/80 dark:bg-zinc-800/80 border border-slate-300 dark:border-zinc-700 hover:bg-white dark:hover:bg-zinc-800 transition"
          >
            <Terminal size={13} />
            {showLogsDrawer ? 'Hide Live Logs' : 'View Live Logs'}
          </button>
        </div>
      </div>

      {/* Queue status notes: worker availability, throttling, ETA, the chat stays available */}
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-600 dark:text-zinc-400">
        {(progress.pages_total ?? 0) > 0 && (
          <span>Pages: {progress.pages_done ?? 0} / {progress.pages_total}</span>
        )}
        {(progress.retrying_count ?? 0) > 0 && (
          <span className="text-amber-700 dark:text-amber-400">Waiting to retry: {progress.retrying_count}</span>
        )}
        {formatDuration(progress.eta_seconds) && !progress.is_paused && (
          <span>About {formatDuration(progress.eta_seconds)} remaining</span>
        )}
        <span>The chatbot keeps answering from the current index while documents are processed.</span>
      </div>
      {progress.workers?.mode === 'external' && progress.workers.online_workers === 0 && (
        <p className="text-[11px] font-medium text-amber-700 dark:text-amber-400">
          No ingestion worker is running. Queued documents start as soon as the ingest-worker service is up.
        </p>
      )}
      {(progress.workers?.throttled || []).map((reason) => (
        <p key={reason} className="text-[11px] font-medium text-amber-700 dark:text-amber-400">
          {THROTTLE_TEXT[reason] || reason}
        </p>
      ))}

      {/* Overall Progress Bar */}
      <div className="space-y-1.5">
        <div className="h-3 w-full bg-slate-200 dark:bg-zinc-800 rounded-full overflow-hidden p-0.5">
          <div
            className="h-full bg-gradient-to-r from-orange-500 via-amber-500 to-emerald-500 rounded-full transition-all duration-300 ease-out"
            style={{ width: `${Math.max(5, progress.overall_progress_pct)}%` }}
          />
        </div>
      </div>

      {/* Live Metrics Grid */}
      <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2 pt-1 text-xs">
        <div className="p-2.5 rounded-xl bg-white/70 dark:bg-zinc-900/70 border border-slate-200 dark:border-zinc-800">
          <span className="text-[10px] text-slate-500 dark:text-zinc-400 uppercase font-semibold">Selected</span>
          <p className="font-bold text-sm text-slate-900 dark:text-white mt-0.5">{progress.total_selected}</p>
        </div>
        <div className="p-2.5 rounded-xl bg-white/70 dark:bg-zinc-900/70 border border-slate-200 dark:border-zinc-800">
          <span className="text-[10px] text-emerald-600 dark:text-emerald-400 uppercase font-semibold">Completed</span>
          <p className="font-bold text-sm text-emerald-600 dark:text-emerald-400 mt-0.5">{progress.completed_count}</p>
        </div>
        <div className="p-2.5 rounded-xl bg-white/70 dark:bg-zinc-900/70 border border-slate-200 dark:border-zinc-800">
          <span className="text-[10px] text-blue-600 dark:text-blue-400 uppercase font-semibold">Processing</span>
          <p className="font-bold text-sm text-blue-600 dark:text-blue-400 mt-0.5">{progress.processing_count}</p>
        </div>
        <div className="p-2.5 rounded-xl bg-white/70 dark:bg-zinc-900/70 border border-slate-200 dark:border-zinc-800">
          <span className="text-[10px] text-amber-600 dark:text-amber-400 uppercase font-semibold">Pending</span>
          <p className="font-bold text-sm text-amber-600 dark:text-amber-400 mt-0.5">{progress.pending_count}</p>
        </div>
        <div className="p-2.5 rounded-xl bg-white/70 dark:bg-zinc-900/70 border border-slate-200 dark:border-zinc-800">
          <span className="text-[10px] text-rose-600 dark:text-rose-400 uppercase font-semibold">Failed</span>
          <p className="font-bold text-sm text-rose-600 dark:text-rose-400 mt-0.5">{progress.failed_count}</p>
        </div>
        <div className="p-2.5 rounded-xl bg-white/70 dark:bg-zinc-900/70 border border-slate-200 dark:border-zinc-800">
          <span className="text-[10px] text-slate-500 dark:text-zinc-400 uppercase font-semibold">Chunks</span>
          <p className="font-bold text-sm text-slate-900 dark:text-white mt-0.5">{progress.total_chunks_generated}</p>
        </div>
        <div className="p-2.5 rounded-xl bg-white/70 dark:bg-zinc-900/70 border border-slate-200 dark:border-zinc-800">
          <span className="text-[10px] text-slate-500 dark:text-zinc-400 uppercase font-semibold">Vectors Stored</span>
          <p className="font-bold text-sm text-slate-900 dark:text-white mt-0.5">{progress.total_embeddings_stored}</p>
        </div>
      </div>

      {/* Documents in progress, each with its own progress */}
      {(progress.active_documents || []).length > 0 && (
        <ul className="space-y-1.5" aria-label="Documents being processed">
          {(progress.active_documents || []).map((d) => (
            <li key={d.document_id} className="p-2 rounded-xl bg-white/70 dark:bg-zinc-900/70 border border-slate-200 dark:border-zinc-800 text-[11px]">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-slate-800 dark:text-zinc-200 truncate">{d.filename}</span>
                <span className="shrink-0 text-slate-500 dark:text-zinc-400">
                  {d.stage}
                  {d.attempt > 1 ? ` · attempt ${d.attempt}/${d.max_attempts}` : ''}
                </span>
              </div>
              <div className="mt-1 h-1.5 w-full bg-slate-200 dark:bg-zinc-800 rounded-full overflow-hidden">
                <div className="h-full bg-orange-500 rounded-full transition-all duration-300" style={{ width: `${Math.max(3, d.progress_pct)}%` }} />
              </div>
            </li>
          ))}
        </ul>
      )}

      {/* Live Logs Collapsible Terminal */}
      {showLogsDrawer && progress.recent_logs && progress.recent_logs.length > 0 && (
        <div className="mt-3 p-3 rounded-xl bg-black/90 font-mono text-[11px] text-emerald-400 border border-zinc-800 max-h-48 overflow-y-auto space-y-1">
          {progress.recent_logs.map((log, i) => (
            <div key={i} className="leading-relaxed">
              {log}
            </div>
          ))}
        </div>
      )}
    </div>
);
