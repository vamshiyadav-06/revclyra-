import type { OperationsSnapshot } from '../../services/api';

/**
 * A healthy GET /admin/operations snapshot for tests (backend/app/observability/operations.py). `over` replaces
 * whole sections; spread `makeOperations().section` to change one field of a section.
 */
export const makeOperations = (over: Partial<OperationsSnapshot> = {}): OperationsSnapshot => ({
  generated_at: '2026-12-25T10:15:30Z',
  window_minutes: 15,
  questions: {
    in_progress: 0,
    waiting: 0,
    last_15m: 12,
    last_60m: 40,
    since_start: 120,
    by_outcome_15m: { verified: 10, partial: 2 },
  },
  degraded: { last_15m: 1, share_15m: 0.0833 },
  unavailable: { last_15m: 0, share_15m: 0 },
  failed: { last_15m: 0, share_15m: 0 },
  retrieval: { p50_ms: 420, p95_ms: 910, samples_15m: 12 },
  providers: [
    { provider: 'groq', calls_15m: 12, failures_15m: 0, failure_share_15m: 0, p95_ms: 2400, last_error: null, paused: false },
    { provider: 'gemini', calls_15m: 0, failures_15m: 0, failure_share_15m: null, p95_ms: null, last_error: null, paused: false },
  ],
  ingestion: {
    available: true,
    tasks: { queued: 3, running: 1, completed: 20 },
    jobs: { running: 1 },
    oldest_queued_seconds: 95,
    live_workers: 1,
    chunks_per_minute_60m: 42.5,
  },
  embedding: { query_timeouts_15m: 0 },
  errors: { requests_15m: 300, http_5xx_15m: 0, http_5xx_share_15m: 0, unhandled_15m: 0, recent: [] },
  resources: {
    process_cpu_percent: 12.5,
    system_cpu_percent: 30,
    process_memory_bytes: 1288490188,
    memory_used_ratio: 0.42,
    memory_limit_bytes: 3221225472,
  },
  evaluation: {
    available: true,
    generated_at: '2026-12-21T12:00:00Z',
    age_seconds: 339330,
    label: 'weekly-2026-12-21',
    dataset_rows: 120,
    reviewed_rows: 120,
    draft_rows: 0,
    provisional: false,
    unsupported_claim_rate: 0.12,
    citation_correctness: 0.85,
    recall_at_10: 0.7,
    recall_basis: 'official',
    tcode_false_acceptances: 0,
    tcode_false_rejections: 1,
    unsupported_question_pass_rate: 0.88,
    questions_evaluated: 120,
    questions_judged: 117,
    lexical_only_questions: 0,
    regressions: [],
    comparison_skipped: null,
  },
  alerts: [],
  ...over,
});
