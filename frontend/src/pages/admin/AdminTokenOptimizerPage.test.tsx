import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { TokenOptimizerConfig, TokenOptimizerOverview, TokenProviderRow, TokenRequestRow, TokenUserRow } from '../../services/api';
import { AdminTokenOptimizerPage } from './AdminTokenOptimizerPage';
import { formFromConfig, hitRate, overridesFromForm, percent, ratioText, tokens, usd } from '../../components/admin/tokenOptimizerFormat';

const config: TokenOptimizerConfig = {
  mode: 'on',
  rollout_percent: 100,
  profiles: {
    SIMPLE: { total: 2150, system: 300, summary: 200, history: 500, memory: 150, rag: 500, question: 200, overhead: 300, output: 2048, rag_chunks: 3, rag_chunk_tokens: 300 },
    MEDIUM: { total: 4300, system: 400, summary: 400, history: 900, memory: 300, rag: 1500, question: 300, overhead: 500, output: 4096, rag_chunks: 5, rag_chunk_tokens: 400 },
    COMPLEX: { total: 6500, system: 500, summary: 700, history: 1000, memory: 500, rag: 3000, question: 300, overhead: 500, output: 8192, rag_chunks: 7, rag_chunk_tokens: 450 },
  },
  history_messages: 6,
  rag_min_chunks: 3,
  rag_max_chunks: 5,
  rag_chunk_tokens: 450,
  rag_min_relevance: 0.05,
  summary_max_tokens: 700,
  output_reserve_tokens: 4096,
  strict_total: false,
  context_windows: { groq: 131072 },
};

const overview: TokenOptimizerOverview = {
  window_days: 7,
  config,
  environment: config,
  summary: {
    requests: 12, applied: 10, shadow: 1, not_applied: { shadow: 1, no_gain: 1 },
    estimated_original_tokens: 90000, estimated_optimized_tokens: 50000, estimated_sent_tokens: 52000,
    estimated_saved_tokens: 38000, estimated_reduction_percent: 46.3, shadow_estimated_saveable_tokens: 2000,
    actual_input_tokens: 51234, actual_output_tokens: 4321, actual_cached_tokens: 1024, calls_with_actual_usage: 11,
    calls_estimated_only: 1, provider_calls: 14, failed_calls: 2, retries: 2, fallback_requests: 1, budget_violations: 0,
    mandatory_overflow_requests: 12, complexity: { SIMPLE: 2, MEDIUM: 6, COMPLEX: 4 }, token_methods: { exact: 12 },
    optimizer_ms_avg: 42.1, estimated_cost_saved_usd: 0, unpriced_saving_requests: 10, actual_cost_usd: 0, unpriced_calls: 11,
    estimate_vs_actual: { calls: 11, median_ratio: 1.012, min_ratio: 0.98, max_ratio: 1.05 },
  },
  components: {
    sections: { rag: { original: 30000, optimized: 12000, allocated: 20000, requests: 12, saved: 18000 } },
    stats: { 'rag.duplicates_removed': 9 },
    cache: { summary_hit: 3, summary_miss: 1 },
  },
  tokenizers: { o200k_base: 'loaded', cl100k_base: 'loaded' },
  calibration: {},
  tokenizer_mismatches: {},
  process_cache: {},
  rows_capped: false,
};

const providers: TokenProviderRow[] = [{
  provider: 'groq', model: 'openai/gpt-oss-120b', key_label: 'groq key 1', calls: 12, successes: 10, failures: 2, retries: 2,
  fallback_answers: 0, actual_input_tokens: 40000, actual_output_tokens: 3000, actual_cached_tokens: 512, estimated_only_calls: 0,
  estimated_sent_tokens: 41000, estimated_saved_tokens: 30000, actual_cost_usd: null, estimated_cost_saved_usd: null,
}];
const users: TokenUserRow[] = [{
  user_id: 'u1', email: 'person@example.invalid', requests: 5, applied: 5, conversations: 2, estimated_original_tokens: 40000,
  estimated_sent_tokens: 20000, estimated_saved_tokens: 20000, actual_input_tokens: 19800, actual_output_tokens: 1500,
}];
const requests: TokenRequestRow[] = [{
  id: 'r1', created_at: '2026-12-17T10:00:00Z', user_id: 'u1', conversation_id: 'c1', path: 'scholar', mode: 'on', applied: true,
  reason: null, complexity: 'MEDIUM', token_method: 'exact', estimated_original_tokens: 8775, estimated_optimized_tokens: 4360,
  estimated_sent_tokens: 4360, profile_total: 4000, effective_total: 6007, mandatory_overflow: 2007, budget_ok: true,
  optimizer_ms: 110,
  calls: [
    { provider: 'groq', model: 'gq', key_label: 'groq key 1', status: 'failure', failure_category: 'rate_limited', input_tokens: 0, output_tokens: 0, cached_tokens: null, tokens_estimated: false },
    { provider: 'gemini', model: 'gm', key_label: 'gemini key 1', status: 'success', failure_category: null, input_tokens: 4402, output_tokens: 300, cached_tokens: null, tokens_estimated: false },
  ],
}];

describe('AdminTokenOptimizerPage', () => {
  it('renders the stored figures and keeps estimated and actual apart', () => {
    const html = renderToStaticMarkup(
      <AdminTokenOptimizerPage initialOverview={overview} initialProviders={providers} initialUsers={users} initialRequests={requests} />,
    );
    expect(html).toContain('90,000 → 52,000 tokens');
    expect(html).toContain('38,000 (46.3% of their original input)');
    expect(html).toContain('51,234 input');
    expect(html).toContain('actual/estimated median 1.012');
    expect(html).toContain('groq key 1');
    expect(html).toContain('person@example.invalid');
    expect(html).toContain('rate_limited');
    expect(html).toContain('4,402');
    expect(html).toContain('unpriced');
    expect(html).toContain('Retrieved context (RAG / GitHub / web)');
  });

  it('says so when there is no data instead of showing numbers', () => {
    const empty = { ...overview, summary: { ...overview.summary, requests: 0 } };
    const html = renderToStaticMarkup(<AdminTokenOptimizerPage initialOverview={empty} />);
    expect(html).toContain('No optimized requests in this window yet.');
    expect(html).toContain('No provider calls recorded');
  });
});

describe('tokenOptimizerFormat', () => {
  it('formats numbers, ratios and cache rates', () => {
    expect(tokens(1234.4)).toBe('1,234');
    expect(tokens(null)).toBe('—');
    expect(percent(1, 4)).toBe('25.0%');
    expect(percent(1, 0)).toBe('—');
    expect(usd(null)).toBe('unpriced');
    expect(ratioText(null)).toBe('no provider-reported usage yet');
    expect(hitRate({ summary_hit: 1, summary_miss: 1 }, 'summary')).toBe('1 hit / 1 miss (50.0%)');
    expect(hitRate({}, 'evidence')).toBe('no lookups');
  });

  it('round-trips the settings form and rejects a profile larger than its total', () => {
    const form = formFromConfig(config);
    const overrides = overridesFromForm(form);
    expect(overrides.profiles?.COMPLEX.rag).toBe(3000);
    expect(overrides.mode).toBe('on');
    form.profiles.SIMPLE.rag = '5000';
    expect(() => overridesFromForm(form)).toThrow(/SIMPLE/);
    const bad = formFromConfig(config);
    bad.rollout_percent = 'x';
    expect(() => overridesFromForm(bad)).toThrow(/Rollout/);
  });
});
