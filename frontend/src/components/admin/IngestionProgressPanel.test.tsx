import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { ProcessingProgress } from '../../types';
import { IngestionProgressPanel } from './IngestionProgressPanel';
import { formatDuration, shouldShowIngestionPanel } from './ingestionProgress';

const base: ProcessingProgress = {
  is_processing: true,
  is_paused: false,
  job_status: 'running',
  total_selected: 40,
  completed_count: 10,
  processing_count: 2,
  pending_count: 28,
  failed_count: 0,
  total_chunks_generated: 900,
  total_embeddings_stored: 700,
  overall_progress_pct: 27,
  current_stage: 'Processed pages 1-25 of 300',
  verification_status: 'Pending',
  summary: null,
  recent_logs: [],
  retrying_count: 1,
  pages_total: 600,
  pages_done: 125,
  eta_seconds: 1500,
  active_documents: [
    { document_id: 'd1', filename: 'BRIM_Admin_Guide.pdf', stage: 'Processed pages 1-25 of 300', progress_pct: 8,
      pages_done: 25, pages_total: 300, chunks: 120, attempt: 2, max_attempts: 3 },
  ],
  workers: { mode: 'embedded', online_workers: 1, total_slots: 2, active_tasks: 2, throttled: [] },
};

const render = (progress: ProcessingProgress, extra: Partial<{ confirmCancel: boolean }> = {}) =>
  renderToStaticMarkup(
    <IngestionProgressPanel
      progress={progress}
      isProcessingAction={false}
      confirmCancel={extra.confirmCancel ?? false}
      showLogsDrawer={false}
      setShowLogsDrawer={() => {}}
      runQueueControl={async () => {}}
      handleCancelClick={() => {}}
      handleQueueNewUploads={() => {}}
    />,
  );

describe('IngestionProgressPanel', () => {
  it('offers Pause and Cancel while running and shows per-document progress, retries and ETA', () => {
    const html = render(base);
    expect(html).toContain('Live Processing Pipeline Active');
    expect(html).toContain('Pause');
    expect(html).not.toContain('>Resume<');
    expect(html).toContain('Cancel');
    expect(html).toContain('BRIM_Admin_Guide.pdf');
    expect(html).toContain('attempt 2/3');
    expect(html).toContain('Pages: 125 / 600');
    expect(html).toContain('Waiting to retry: 1');
    expect(html).toContain('About 25 min remaining');
    expect(html).toContain('keeps answering from the current index');
  });

  it('offers Resume when paused, without an ETA', () => {
    const html = render({ ...base, is_processing: false, is_paused: true, job_status: 'paused' });
    expect(html).toContain('Processing paused');
    expect(html).toContain('Resume');
    expect(html).not.toContain('remaining');
  });

  it('asks for a second click before cancelling', () => {
    expect(render(base, { confirmCancel: true })).toContain('Click again to cancel the run');
  });

  it('warns when no external worker is running and when the worker is throttled', () => {
    const html = render({
      ...base,
      workers: { mode: 'external', online_workers: 0, total_slots: 0, active_tasks: 0, throttled: ['LOW_MEMORY'] },
    });
    expect(html).toContain('No ingestion worker is running');
    expect(html).toContain('Free memory is low');
  });
});

describe('shouldShowIngestionPanel', () => {
  it('shows for running or paused runs and hides for finished or cancelled ones', () => {
    expect(shouldShowIngestionPanel(base)).toBe(true);
    expect(shouldShowIngestionPanel({ ...base, is_processing: false, is_paused: true })).toBe(true);
    expect(shouldShowIngestionPanel({ ...base, is_processing: false, overall_progress_pct: 100, job_status: 'completed' })).toBe(false);
    expect(shouldShowIngestionPanel({ ...base, is_processing: false, overall_progress_pct: 40, job_status: 'cancelled' })).toBe(false);
  });
});

describe('formatDuration', () => {
  it('formats seconds, minutes and hours', () => {
    expect(formatDuration(null)).toBeNull();
    expect(formatDuration(42)).toBe('42s');
    expect(formatDuration(1500)).toBe('25 min');
    expect(formatDuration(7500)).toBe('2 h 5 min');
  });
});
