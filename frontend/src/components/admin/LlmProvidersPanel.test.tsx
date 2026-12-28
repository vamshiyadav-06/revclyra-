import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { LlmCircuit, LlmProviderHealth, LlmProvidersHealth, LlmProvidersMetrics, LlmUsageTotals } from '../../services/api';
import { LlmProvidersPanel } from './LlmProvidersPanel';
import { ago, costText, countingSinceText } from './llmProvidersFormat';

const NOW = 1_800_000_000;

const circuit = (over: Partial<LlmCircuit> = {}): LlmCircuit => ({
  provider: 'groq',
  state: 'closed',
  enabled: true,
  consecutive_failures: 0,
  failure_threshold: 5,
  cooldown_seconds: 60,
  opened_at: null,
  retry_at: null,
  probe_in_progress: false,
  times_opened: 0,
  last_failure_at: null,
  last_failure_category: null,
  ...over,
});

const provider = (over: Partial<LlmProviderHealth> = {}): LlmProviderHealth => ({
  provider: 'groq',
  status: 'healthy',
  reasons: [],
  allowed: true,
  key_count: 2,
  circuit: circuit(),
  last_success_at: NOW - 120,
  last_failure_at: null,
  last_failure_category: null,
  avg_latency_ms: 840,
  success_rate: 0.95,
  requests: 20,
  failures: 1,
  active_check: null,
  models: [
    {
      model: 'qwen/qwen3-32b',
      status: 'healthy',
      excluded_reason: null,
      free_tier: false,
      priced: false,
      offered_by_provider: true,
      keys_cooling_down: [],
      requests: 20,
      failures: 1,
      success_rate: 0.95,
      avg_latency_ms: 840,
      last_success_at: NOW - 120,
    },
  ],
  ...over,
});

const health = (providers: LlmProviderHealth[]): LlmProvidersHealth => ({
  providers,
  provider_order: ['groq', 'gemini', 'openrouter'],
  routing_strategy: 'priority',
  health_check_interval_seconds: 300,
  state_shared_across_workers: true,
  generated_at: NOW,
});

const totals = (over: Partial<LlmUsageTotals> = {}): LlmUsageTotals => ({
  requests: 20,
  successes: 19,
  failures: 1,
  provider_failures: 1,
  fallback_answers: 3,
  input_tokens: 12000,
  output_tokens: 3400,
  estimated_cost_usd: 0,
  calls_with_unknown_cost: 19,
  calls_with_estimated_tokens: 2,
  avg_latency_ms: 840,
  success_rate: 0.95,
  ...over,
});

const metrics = (over: Partial<LlmProvidersMetrics> = {}): LlmProvidersMetrics => ({
  providers: { groq: totals() },
  models: [],
  budget: {
    daily: { limit_usd: null, estimated_spent_usd: 0, exhausted: false },
    monthly: { limit_usd: null, estimated_spent_usd: 0, exhausted: false },
    exhausted: false,
    pricing_configured: false,
  },
  cost_is_estimate: true,
  notes: ['Costs are estimates from LLM_MODEL_PRICING.'],
  state_shared_across_workers: true,
  generated_at: NOW,
  ...over,
});

const text = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
const rowText = (html: string, attr: string) => {
  const match = html.match(new RegExp(`<tr ${attr}>(.*?)</tr>`));
  return match ? text(match[1]).trim() : null;
};

describe('LLM providers panel', () => {
  it('shows a loading state before the data arrives', () => {
    const html = renderToStaticMarkup(<LlmProvidersPanel />);
    expect(html).toContain('aria-label="Loading LLM provider status"');
    expect(html).not.toContain('<table');
  });

  it('shows provider health, circuit, latency, success rate, usage and last success', () => {
    const html = renderToStaticMarkup(<LlmProvidersPanel initialHealth={health([provider()])} initialMetrics={metrics()} now={NOW} />);
    const row = rowText(html, 'data-provider="groq"');
    expect(row).toContain('Groq');
    expect(row).toContain('healthy');
    expect(row).toContain('closed 0/5 failures');
    expect(row).toContain('840 ms');
    expect(row).toContain('95.0%');
    expect(row).toContain('2 min ago');
    expect(row).toContain('12,000 / 3,400');
    expect(row).toContain('2 estimated');
    expect(text(html)).toContain('Order: Groq → Gemini → OpenRouter');
  });

  it('never shows an unpriced cost as zero', () => {
    const html = renderToStaticMarkup(<LlmProvidersPanel initialHealth={health([provider()])} initialMetrics={metrics()} now={NOW} />);
    expect(rowText(html, 'data-provider="groq"')).toContain('unknown (no price)');
    expect(rowText(html, 'data-provider="groq"')).not.toContain('$0');
    expect(text(html)).toContain('no model prices configured');
  });

  it('shows an open circuit with its retry time and a down provider with its reason', () => {
    const down = provider({
      status: 'down',
      reasons: ['circuit open'],
      circuit: circuit({ state: 'open', consecutive_failures: 5, opened_at: NOW - 20, retry_at: NOW + 40 }),
    });
    const row = rowText(renderToStaticMarkup(<LlmProvidersPanel initialHealth={health([down])} initialMetrics={metrics()} now={NOW} />), 'data-provider="groq"');
    expect(row).toContain('down circuit open');
    expect(row).toContain('open retry in 40 s');
  });

  it('lists model availability with the reason a model is not used', () => {
    const p = provider({
      provider: 'openrouter',
      models: [
        { ...provider().models[0], model: 'liquid/lfm:free', status: 'unavailable', free_tier: true, offered_by_provider: false },
        { ...provider().models[0], model: 'x/paid', status: 'excluded', excluded_reason: 'free_models_required' },
      ],
    });
    const html = renderToStaticMarkup(<LlmProvidersPanel initialHealth={health([p])} initialMetrics={metrics()} now={NOW} />);
    expect(rowText(html, 'data-model="openrouter:liquid/lfm:free"')).toContain('unavailable not offered by the provider');
    expect(rowText(html, 'data-model="openrouter:x/paid"')).toContain('excluded free models required');
  });

  it('shows an empty state when no provider is listed', () => {
    const html = renderToStaticMarkup(<LlmProvidersPanel initialHealth={health([])} initialMetrics={metrics()} now={NOW} />);
    expect(text(html)).toContain('No LLM providers are configured.');
  });

  it('formats costs and times', () => {
    expect(costText({ requests: 0, estimated_cost_usd: 0, calls_with_unknown_cost: 0 })).toBe('—');
    expect(costText({ requests: 4, estimated_cost_usd: 0.0123, calls_with_unknown_cost: 0 })).toBe('$0.0123 est.');
    expect(costText({ requests: 4, estimated_cost_usd: 2.5, calls_with_unknown_cost: 1 })).toBe('$2.50 est. + 1 unpriced');
    expect(costText({ requests: 4, estimated_cost_usd: 0, calls_with_unknown_cost: 0 })).toBe('$0.0000 est.');
    expect(ago(null, NOW)).toBe('never');
    expect(ago(NOW - 7200, NOW)).toBe('2 h ago');
  });
});

describe('countingSinceText', () => {
  it('explains that per-process counters restart with the backend', () => {
    const text = countingSinceText(NOW, false);
    expect(text).toMatch(/^Usage counted since /);
    expect(text).toContain('a restart or auto-reload clears them (set REDIS_URL to keep them)');
  });

  it('says shared counters come from Redis, and nothing without a start time', () => {
    expect(countingSinceText(NOW, true)).toContain('(shared through Redis)');
    expect(countingSinceText(undefined, false)).toBe('');
  });
});
