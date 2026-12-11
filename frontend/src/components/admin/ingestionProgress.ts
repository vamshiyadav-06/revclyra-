import type { ProcessingProgress } from '../../types';

/** Formatting and visibility rules of the ingestion-queue panel (IngestionProgressPanel.tsx). */

export const formatDuration = (seconds?: number | null): string | null => {
  if (seconds === null || seconds === undefined || seconds < 0) return null;
  if (seconds < 60) return `${Math.max(1, Math.round(seconds))}s`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return `${hours} h ${minutes % 60} min`;
};

export const shouldShowIngestionPanel = (progress: ProcessingProgress): boolean =>
  Boolean((progress.is_processing || progress.is_paused || (progress.total_selected > 0 && progress.overall_progress_pct < 100 && progress.job_status !== 'cancelled')));
