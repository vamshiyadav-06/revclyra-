import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { OperationsSnapshot } from '../../services/api';
import { AdminTile } from '../../components/admin/shell/AdminTile';
import { OperationsCard } from './OperationsCard';
import { makeOperations as snapshot } from './testOperations';

const render = (initial?: OperationsSnapshot) => renderToStaticMarkup(<OperationsCard initial={initial} />);
const text = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
/** The markup of the stats tile labelled `label` (a tile holds no nested div). */
const tile = (html: string, label: string) =>
  html.match(new RegExp(`<div class="adm-tile [^"]*"[^>]*><span class="adm-tile-label">${label}</span>.*?</div>`))?.[0] ?? '';
/** The text of the provider row for `provider` in the providers list. */
const providerRow = (html: string, provider: string) => {
  const match = html.match(new RegExp(`<dt>${provider}(?:<span[^>]*>[^<]*</span>)?</dt><dd>(.*?)</dd>`));
  return match ? text(match[1]).trim() : '';
};

describe('Operations card', () => {
  it('shows the six operational figures', () => {
    const html = render(snapshot({ questions: { ...snapshot().questions, last_15m: 42, in_progress: 2, waiting: 1 } }));
    for (const label of ['Questions', 'Retrieval time', 'Providers', 'Ingestion', 'Degraded answers', 'CPU and memory'])
      expect(tile(html, label), label).not.toBe('');
    expect(html).toContain('class="adm-tiles adm-tiles-6"');
    expect(text(tile(html, 'Questions'))).toContain('42');
    expect(text(html)).toContain('2 running · 1 waiting');
    expect(text(tile(html, 'CPU and memory'))).toContain('42%');
    expect(text(tile(html, 'CPU and memory'))).toContain('CPU 13% · 1.2 GB');
  });

  it('counts queued, running and retrying ingestion tasks and names the live workers', () => {
    const ingestion = { ...snapshot().ingestion, tasks: { queued: 3, running: 1, retry_wait: 2, completed: 20 } };
    const copy = text(tile(render(snapshot({ ingestion })), 'Ingestion'));
    expect(copy).toContain(' 6 ');
    expect(copy).toContain('1 live worker · oldest 2 min');
  });

  it('formats retrieval time in ms below a second and in seconds above', () => {
    const copy = text(tile(render(snapshot({ retrieval: { p50_ms: 850, p95_ms: 1240, samples_15m: 30 } })), 'Retrieval time'));
    expect(copy).toContain('1.2 s');
    expect(copy).toContain('p95 · p50 850 ms');
  });

  it('shows no data rather than zero when nothing was measured', () => {
    const html = render(
      snapshot({
        retrieval: { p50_ms: null, p95_ms: null, samples_15m: 0 },
        degraded: { last_15m: 0, share_15m: null },
        questions: { ...snapshot().questions, last_15m: 0 },
      }),
    );
    expect(text(tile(html, 'Retrieval time'))).toContain('No data');
    expect(text(tile(html, 'Retrieval time'))).not.toContain('Unavailable');
    expect(text(html)).not.toContain('0 ms');
    expect(text(tile(html, 'Degraded answers'))).toContain('No answers');
  });

  it('lists active alerts with their severity', () => {
    const message = 'Every LLM provider call failed in the last 15 minutes (6 failures, none answered).';
    const html = render(snapshot({ alerts: [{ name: 'RevClyraAllLLMProvidersFailing', severity: 'critical', message }] }));
    expect(html).toMatch(/<ul[^>]*role="list"/);
    const items = [...html.matchAll(/<li[^>]*>(.*?)<\/li>/g)].map(([, inner]) => text(inner).trim());
    expect(items).toEqual([`${message} critical`]);
    expect(html).toContain('<span class="adm-tag">critical</span>');
    expect(text(html)).not.toContain('No active alerts');
  });

  it('says when there are no active alerts', () => {
    expect(text(render(snapshot()))).toContain('No active alerts');
  });

  it('colours each tile by the most severe alert that concerns it', () => {
    const html = render(
      snapshot({
        alerts: [
          { name: 'RevClyraAllLLMProvidersFailing', severity: 'critical', message: 'Every LLM provider call failed.' },
          { name: 'RevClyraLLMProviderFailing', severity: 'warning', message: 'groq: 60% of calls failed.' },
          { name: 'RevClyraMemoryHigh', severity: 'warning', message: 'Memory use is at 91% of the limit.' },
        ],
      }),
    );
    expect(tile(html, 'Providers')).toContain('adm-tone-danger');
    expect(tile(html, 'CPU and memory')).toContain('adm-tone-warn');
    expect(tile(html, 'Questions')).toContain('adm-tone-neutral');
  });

  it('colours the questions tile when answers fail', () => {
    const html = render(
      snapshot({
        alerts: [
          { name: 'RevClyraFailedAnswersHigh', severity: 'critical', message: '20% of questions failed with an error.' },
        ],
      }),
    );
    expect(tile(html, 'Questions')).toContain('adm-tone-danger');
  });

  it('names a failing provider and its last error', () => {
    const html = render(
      snapshot({
        providers: [
          { provider: 'groq', calls_15m: 10, failures_15m: 6, failure_share_15m: 0.6, p95_ms: 1800, last_error: 'rate_limited', paused: true },
          { provider: 'gemini', calls_15m: 4, failures_15m: 0, failure_share_15m: 0, p95_ms: 950, last_error: null, paused: false },
        ],
      }),
    );
    const providers = text(tile(html, 'Providers'));
    expect(providers).toContain('6 failures');
    expect(providers).toContain('groq 6 failed, paused');
    expect(providers).not.toContain('gemini');
    const row = providerRow(html, 'groq');
    expect(row).toContain('10 calls · 6 failed (60%) · p95 1.8 s · rate_limited');
    expect(row).toContain('paused');
    expect(providerRow(html, 'gemini')).toBe('4 calls · 0 failed (0%) · p95 950 ms');
  });

  it('says all providers are answering when none failed or paused', () => {
    expect(text(tile(render(snapshot()), 'Providers'))).toContain('All answering');
  });

  it('marks ingestion unavailable when the queue could not be read', () => {
    const ingestion = {
      available: false,
      tasks: null,
      jobs: null,
      oldest_queued_seconds: null,
      live_workers: null,
      chunks_per_minute_60m: null,
    };
    const copy = text(tile(render(snapshot({ ingestion })), 'Ingestion'));
    expect(copy).toContain('Unavailable');
    expect(copy).not.toMatch(/\b0\b/);
  });

  it('shows recent errors with their request id', () => {
    const recent = [{ at: '2026-12-25T10:14:02Z', route: '/api/chats/{chat_id}/messages', error: 'RuntimeError', request_id: 'req-12345678' }];
    const copy = text(render(snapshot({ errors: { ...snapshot().errors, unhandled_15m: 1, recent } })));
    expect(copy).toContain('Recent errors');
    expect(copy).toContain('/api/chats/{chat_id}/messages');
    expect(copy).toContain('RuntimeError');
    expect(copy).toContain('req-12345678');
    expect(text(render(snapshot()))).not.toContain('Recent errors');
  });

  it('shows when the figures were generated, with a refresh button', () => {
    const html = render(snapshot());
    expect(text(html)).toMatch(/Updated \d{2}:\d{2}:\d{2}/);
    expect(html).toMatch(/<button[^>]*>.*?Refresh<\/button>/);
  });

  it('shows the answer quality panel with the latest figures', () => {
    const copy = text(render(snapshot()));
    expect(copy).toContain('Answer quality');
    expect(copy).toMatch(/Last run 2026-12-2\d \d{2}:\d{2} · weekly-2026-12-21/);
    expect(copy).toContain('Expert-reviewed');
    expect(copy).toContain('Unsupported claims 12%');
    expect(copy).toContain('Citation correctness 85%');
    expect(copy).toContain('Recall@10 70%');
    expect(copy).toContain('T-codes wrong kept 0 · correct removed 1');
    expect(copy).toContain('Unsupported questions 88% handled as expected');
    expect(copy).not.toContain('provisional');
    expect(copy).not.toContain('Worse than the accepted run');
  });

  it('says when no evaluation has run yet', () => {
    const copy = text(render(snapshot({ evaluation: { available: false } })));
    expect(copy).toContain('No evaluation run yet.');
    expect(copy).not.toContain('Could not read the latest evaluation.');
    expect(copy).not.toContain('Unsupported claims');
  });

  it('says when the latest evaluation could not be read', () => {
    const copy = text(render(snapshot({ evaluation: { available: false, error: 'unreadable' } })));
    expect(copy).toContain('Could not read the latest evaluation.');
    expect(copy).not.toContain('No evaluation run yet.');
  });

  it('labels provisional results', () => {
    const evaluation = {
      ...snapshot().evaluation,
      provisional: true,
      reviewed_rows: 18,
      draft_rows: 100,
      recall_basis: 'provisional',
      citation_correctness: null,
    } as OperationsSnapshot['evaluation'];
    const copy = text(render(snapshot({ evaluation })));
    expect(copy).toContain('Provisional (18 of 120 reviewed)');
    expect(copy).not.toContain('Expert-reviewed');
    expect(copy).toContain('Recall@10 70% provisional');
    expect(copy).toContain('Citation correctness n/a');
  });

  it('lists regressions against the accepted run', () => {
    const evaluation = {
      ...snapshot().evaluation,
      regressions: [
        { metric: 'unsupported_claim_rate', accepted: 0.1, latest: 0.17 },
        { metric: 'tcode_false_rejections', accepted: 1, latest: 3 },
      ],
    } as OperationsSnapshot['evaluation'];
    const html = render(snapshot({ evaluation }));
    const list = html.match(/<ul[^>]*aria-label="Worse than the accepted run"[^>]*>(.*?)<\/ul>/)?.[1] ?? '';
    const items = [...list.matchAll(/<li[^>]*>(.*?)<\/li>/g)].map(([, inner]) => text(inner).trim());
    expect(items).toEqual(['Unsupported claims 10% → 17%', 'Correct T-codes removed 1 → 3']);
  });

  it('shows how many questions the figures cover', () => {
    const copy = text(render(snapshot()));
    expect(copy).toContain('Questions judged 117 of 120');
    expect(copy).not.toContain('keyword-only');
  });

  it('warns when questions used keyword-only retrieval', () => {
    const evaluation = { ...snapshot().evaluation, lexical_only_questions: 3 } as OperationsSnapshot['evaluation'];
    expect(text(render(snapshot({ evaluation })))).toContain(
      '3 questions used keyword-only retrieval, so this run does not measure the normal search.',
    );
  });

  it('says when the run was not compared with an accepted run', () => {
    const evaluation = { ...snapshot().evaluation, comparison_skipped: 'no accepted run' } as OperationsSnapshot['evaluation'];
    expect(text(render(snapshot({ evaluation })))).toContain('Not compared with an accepted run: no accepted run.');
  });

  it('colours no tile for the evaluation alerts', () => {
    const html = render(
      snapshot({
        alerts: [
          { name: 'RevClyraEvalRegression', severity: 'warning', message: 'The latest answer-quality evaluation got worse.' },
          { name: 'RevClyraEvalStale', severity: 'warning', message: 'The latest answer-quality evaluation is 9 days old.' },
        ],
      }),
    );
    for (const label of ['Questions', 'Retrieval time', 'Providers', 'Ingestion', 'Degraded answers', 'CPU and memory'])
      expect(tile(html, label), label).toContain('adm-tone-neutral');
    expect(text(html)).toContain('The latest answer-quality evaluation is 9 days old.');
  });

  it('shows a loading state without data', () => {
    const html = render();
    expect(html).toContain('aria-label="Loading operations"');
    expect(html).not.toContain('Updated');
  });
});

describe('AdminTile empty text', () => {
  const tileHtml = (props: Partial<Parameters<typeof AdminTile>[0]>) =>
    renderToStaticMarkup(<AdminTile label="Figure" value={null} {...props} />);

  it('replaces "Unavailable" only when the value is missing without an error', () => {
    expect(tileHtml({ emptyText: 'No data' })).toContain('No data');
    expect(tileHtml({ emptyText: 'No data', error: true })).toContain('Unavailable');
    expect(tileHtml({ emptyText: 'No data', error: true })).not.toContain('No data');
    expect(tileHtml({})).toContain('Unavailable');
    expect(tileHtml({ value: 3, emptyText: 'No data' })).not.toContain('No data');
  });
});
