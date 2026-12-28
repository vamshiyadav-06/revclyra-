import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type {
  LlmLimitDetail,
  LlmLimitName,
  LlmProviderName,
  LlmResourceKey,
  LlmResourceRouting,
  LlmResourceSettings,
  LlmResourceSettingsResponse,
  LlmResourceUsers,
  LlmResourcesOverview,
} from '../../services/api';
import { AdminLlmResourcesPage } from './AdminLlmResourcesPage';
import {
  formFromSettings,
  limitFieldValue,
  limitPlaceholder,
  limitStateText,
  limitText,
  overridesFromForm,
  remainingText,
  usageAgainst,
  reasonLabel,
  sharedStateText,
  usageOf,
  userLimitValue,
  waitText,
} from '../../components/admin/llmResourcesFormat';

const settings: LlmResourceSettings = {
  user_daily_tokens: 50000,
  user_monthly_tokens: 0,
  user_max_concurrent: 3,
  global_max_concurrent: 0,
  request_token_estimate: 4000,
  fair_share: 0.5,
  queue_enabled: true,
  queue_max_wait_seconds: 30,
  queue_max_per_user: 2,
  queue_max_size: 200,
  queue_max_retries: 2,
  provider_limits: { groq: { max_concurrent: 8, rpm: 30, tpm: 12000, daily_tokens: 0 } },
  quota_groups: {},
  provider_enabled: { gemini: false },
  provider_priority: ['groq'],
  model_priority: {},
  routing_weights: { priority: 0.4 },
  routing_strategy: 'priority',
};

const overview: LlmResourcesOverview = {
  providers: [
    {
      provider: 'groq',
      enabled: true,
      configured: true,
      models: ['openai/gpt-oss-120b'],
      model_scores: [{ model: 'openai/gpt-oss-120b', score: 0.9 }],
      keys: [
        {
          label: 'groq key 1', slot: 'groq', ordinal: 1, state: 'available', cooldown_seconds: 0, models_cooling_down: 0,
          quota_group: 'groq', last_success_at: 990, last_failure_at: null, last_failure_category: null, successes: 12, failures: 0,
        },
        {
          label: 'groq key 2', slot: 'groq#1', ordinal: 2, state: 'rejected', cooldown_seconds: 3500, models_cooling_down: 1,
          quota_group: 'groq', last_success_at: null, last_failure_at: 900, last_failure_category: 'auth_error', successes: 0, failures: 3,
        },
      ],
      keys_available: 1,
      limits: { max_concurrent: 8, rpm: 30, tpm: 12000, daily_tokens: null },
      quota_groups: [
        { group: 'groq', requests_this_minute: 4, tokens_this_minute: 6000, tokens_today: 90000,
          remaining: { rpm: 26, tpm: 6000, daily_tokens: null }, keys: ['groq key 1', 'groq key 2'] },
      ],
      circuit: { state: 'closed' } as LlmResourcesOverview['providers'][number]['circuit'],
      in_flight: 2,
      users: 2,
    },
  ],
  provider_scores: [{ provider: 'groq', score: 0.9 }],
  routing_strategy: 'priority',
  queue: { size: 1, max_size: 200, enabled: true },
  stats: { refusals: {}, exhaustion: {}, queue: {}, global_in_flight: 2, last_exhausted_at: null, last_exhausted_reason: null },
  state_shared_across_workers: false,
  accounting_pending: 0,
  notes: ['Remaining quota is shown only for limits configured here.'],
  generated_at: 1000,
};

const users: LlmResourceUsers = {
  users: [
    {
      user_id: 'u1', email: 'ana@example.com', name: 'Ana', is_admin: false, calls: 40, successes: 39, failures: 1,
      input_tokens: 30000, output_tokens: 9000, day_tokens: 42000, month_tokens: 120000, last_call_at: null,
      limits: { daily_tokens: 50000, monthly_tokens: 0, max_concurrent: 3, priority: 1 }, has_own_limits: false,
      in_flight: 1, remaining_today: 8000, remaining_this_month: null, approaching_limit: true, priority_label: 'normal',
    },
  ],
  defaults: { daily_tokens: 50000, monthly_tokens: 0, max_concurrent: 3 },
  generated_at: 1000,
};

const routing: LlmResourceRouting = {
  hours: 24,
  requests: 41,
  avg_calls_per_request: 1.2,
  providers: [{ provider: 'groq', calls: 45, successes: 40, failures: 5, fallback_answers: 0, avg_latency_ms: 812.4 }],
  event_counts: [{ kind: 'exhausted', reason: 'not_temporary', count: 2 }],
  recent_events: [],
  queue_size: 1,
  generated_at: 1000,
};

describe('AdminLlmResourcesPage', () => {
  const html = renderToStaticMarkup(
    <AdminLlmResourcesPage initialOverview={overview} initialUsers={users} initialRouting={routing} initialSettings={settings} />,
  );

  it('shows providers, keys by ordinal, quota windows and the queue', () => {
    expect(html).toContain('LLM resources &amp; quotas');
    expect(html).toContain('1 of 2');
    expect(html).toContain('groq key 2');
    expect(html).toContain('rejected');
    expect(html).toContain('back in 58 min');
    expect(html).toContain('6,000 / 12,000 (50%)');
    expect(html).toContain('queue 1 waiting');
    expect(html).toContain('state is per worker');
  });

  it('shows routing results and resource exhaustion events', () => {
    expect(html).toContain('41 answers');
    expect(html).toContain('No capacity — every provider blocked for long (rejected keys, daily quota): 2');
    expect(html).toContain('812 ms');
  });

  it('shows per-user usage, remaining budget and users near their limit', () => {
    expect(html).toContain('42,000 / 50,000 (84%)');
    expect(html).toContain('8,000 left');
    expect(html).toContain('near limit');
  });

  it('renders the controls with the effective values', () => {
    expect(html).toContain('value="50000"');
    expect(html).toContain('Save controls');
  });
});

describe('llmResourcesFormat', () => {
  it('turns the form back into validated overrides', () => {
    const form = formFromSettings(settings);
    const out = overridesFromForm(form);
    expect(out.user_daily_tokens).toBe(50000);
    expect(out.fair_share).toBe(0.5);
    expect(out.provider_enabled).toEqual({ groq: true, gemini: false, openrouter: true });
    expect(out.provider_priority).toEqual(['groq']);
    // 0 is the older spelling of "no limit": sent as "unlimited". An empty provider is not sent (not configured).
    expect((out.provider_limits as Record<string, Record<string, unknown>>).groq).toEqual({ max_concurrent: 8, rpm: 30, tpm: 12000, daily_tokens: 'unlimited' });
    expect((out.provider_limits as Record<string, unknown>).gemini).toBeUndefined();
    expect(out.key_limits).toEqual({});
  });

  it('rejects invalid input with a readable message', () => {
    const form = formFromSettings(settings);
    expect(() => overridesFromForm({ ...form, fair_share: '2' })).toThrow('fair share');
    expect(() => overridesFromForm({ ...form, user_daily_tokens: '-5' })).toThrow('user daily tokens');
    expect(() => overridesFromForm({ ...form, provider_priority: 'groq, claude' })).toThrow('unknown provider');
    expect(() => overridesFromForm({ ...form, provider_priority: 'groq, groq' })).toThrow('twice');
    expect(() =>
      overridesFromForm({ ...form, provider_limits: { ...form.provider_limits, groq: { ...form.provider_limits.groq, rpm: '1.5' } } }),
    ).toThrow('whole number');
  });

  it('formats limits, usage and waits', () => {
    expect(limitText(null)).toBe('no limit');
    expect(limitText(0)).toBe('no limit');
    expect(usageOf(5, null)).toBe('5');
    expect(waitText(30)).toBe('30 s');
    expect(waitText(7200)).toBe('2 h');
    expect(reasonLabel('fair_share')).toBe("user's fair share reached");
    expect(userLimitValue('')).toBeNull();
    expect(userLimitValue('0')).toBe(0);
    expect(() => userLimitValue('x')).toThrow();
  });
});

describe('shared state line', () => {
  const base = {
    required: true, redis_configured: true, redis_reachable: true, mode: 'redis', strict_failures: 0,
    last_failure_at: null, last_recovered_at: null, worker_pid: 1, workers_sharing_limits: 2, interrupted_answers_recovered: 0,
  };
  it('says whether the limits are shared, refused or per worker', () => {
    expect(sharedStateText(base)).toBe('limits shared through Redis by 2 workers');
    expect(sharedStateText({ ...base, mode: 'refusing_new_answers', redis_reachable: false }))
      .toBe('Redis unreachable: new answers are refused until it is back');
    expect(sharedStateText({ ...base, required: false, mode: 'per_process' })).toContain('per worker');
  });

  it('is shown in the overview, without any Redis address', () => {
    const html = renderToStaticMarkup(
      <AdminLlmResourcesPage initialOverview={{ ...overview, shared_state: base }} initialUsers={users} initialRouting={routing} initialSettings={settings} />,
    );
    expect(html).toContain('limits shared through Redis by 2 workers');
    expect(html).not.toContain('redis://');
  });
});

// ------------------------------------------------------------------ provider and per-key quota limits
const limited = (value: number, source: LlmLimitDetail['source'] = 'admin'): LlmLimitDetail => ({ state: 'limited', value, source });
const unlimited: LlmLimitDetail = { state: 'unlimited', value: null, source: 'environment' };
const unset: LlmLimitDetail = { state: 'not_configured', value: null, source: null };
const none = { max_concurrent: unset, rpm: unset, tpm: unset, daily_tokens: unset };
const NAMES: LlmProviderName[] = ['groq', 'gemini', 'openrouter'];
const SUFFIXES = ['', '#1', '#2', '#3'];

function key(provider: LlmProviderName, n: number, limits: Record<LlmLimitName, LlmLimitDetail> = none): LlmResourceKey {
  return {
    label: `${provider} key ${n + 1}`, slot: provider + SUFFIXES[n], ordinal: n + 1, state: 'available', cooldown_seconds: 0,
    models_cooling_down: 0, quota_group: provider, last_success_at: null, last_failure_at: null, last_failure_category: null,
    successes: 0, failures: 0, limits,
    usage: { in_flight: 0, requests_this_minute: n === 1 ? 2 : 0, tokens_this_minute: n === 1 ? 700 : 0, tokens_today: n === 1 ? 700 : 0 },
    remaining: { max_concurrent: null, rpm: n === 1 && provider === 'groq' ? 1 : null, tpm: null, daily_tokens: null },
  };
}

const quotaOverview: LlmResourcesOverview = {
  ...overview,
  providers: NAMES.map((provider) => ({
    ...overview.providers[0],
    provider,
    keys: [0, 1, 2, 3].map((n) =>
      key(provider, n, provider === 'groq' && n === 1 ? { ...none, rpm: limited(3), daily_tokens: unlimited } : none),
    ),
    keys_available: 4,
    limits: provider === 'groq' ? { max_concurrent: null, rpm: 30, tpm: null, daily_tokens: null } : { max_concurrent: null, rpm: null, tpm: null, daily_tokens: null },
    limit_details: provider === 'groq' ? { max_concurrent: unset, rpm: limited(30, 'environment'), tpm: unlimited, daily_tokens: unset } : none,
    quota_groups: [{ group: provider, requests_this_minute: 2, tokens_this_minute: 700, tokens_today: 700,
                     remaining: { rpm: provider === 'groq' ? 28 : null, tpm: null, daily_tokens: null }, keys: [] }],
  })),
};

const settingsResponse: LlmResourceSettingsResponse = {
  effective: { ...settings, provider_limits: { groq: { rpm: 30, tpm: 'unlimited' } }, key_limits: { 'groq#1': { rpm: 3, daily_tokens: 'unlimited' } } },
  environment: { ...settings, provider_limits: { groq: { rpm: 30, tpm: 'unlimited' } }, key_limits: {} },
  admin_overrides: { provider_limits: {}, key_limits: { 'groq#1': { rpm: 3, daily_tokens: 'unlimited' } } },
  limit_sources: { groq: { rpm: 'environment', tpm: 'environment' }, 'key:groq#1': { rpm: 'admin', daily_tokens: 'admin' } },
  key_slots: NAMES.flatMap((provider) => SUFFIXES.map((suffix, n) => ({ slot: provider + suffix, label: `${provider} key ${n + 1}`, provider }))),
};

describe('provider quota dashboard', () => {
  const html = renderToStaticMarkup(
    <AdminLlmResourcesPage initialOverview={quotaOverview} initialUsers={users} initialRouting={routing} initialSettings={settingsResponse} />,
  );
  const cell = (state: string) => html.split(`data-limit-state="${state}"`).length - 1;

  it('shows configured values, "Unlimited" and "Not configured", never "not set"', () => {
    expect(html).not.toContain('not set');
    expect(html).toContain('Not configured');
    expect(html).toContain('Unlimited');
    expect(html).toContain('from the environment');
    // Provider table: groq rpm limited + tpm unlimited; the other 10 provider cells not configured.
    expect(cell('limited')).toBeGreaterThanOrEqual(2);
    expect(cell('unlimited')).toBeGreaterThanOrEqual(2);
  });

  it('shows every key of every provider with its own use and remaining quota', () => {
    for (const provider of NAMES) for (let n = 1; n <= 4; n += 1) expect(html).toContain(`data-slot="${provider}${SUFFIXES[n - 1]}"`);
    expect(html).toContain('2 / 3 (67%)'); // groq key 2: 2 requests of its 3 per minute
    expect(html).toContain('1 left · set by an administrator');
    expect(html).toContain('2 / 30 (7%)'); // groq quota group against the provider rpm
    expect(html).toContain('28 left');
  });

  it('edits provider and key limits, inheriting the environment when empty', () => {
    expect(html).toContain('aria-label="groq key 2 Requests / min"');
    expect(html).toContain('aria-label="openrouter key 4 Tokens / day"');
    expect(html).toContain('placeholder="env: 30"'); // groq rpm comes from the environment
    expect(html).toContain('placeholder="env: unlimited"');
    expect(html).toContain('value="3"'); // the administrator's own value for groq key 2
  });
});

describe('quota limit format', () => {
  it('names the three states', () => {
    expect(limitStateText(limited(30))).toBe('30');
    expect(limitStateText(unlimited)).toBe('Unlimited');
    expect(limitStateText(unset)).toBe('Not configured');
    expect(limitStateText(undefined, 12000)).toBe('12,000'); // an older backend's plain number
    expect(limitStateText(undefined, null)).toBe('Not configured');
  });

  it('shows remaining quota only when it is known', () => {
    expect(remainingText(limited(30), 12)).toBe('12 left');
    expect(remainingText(unlimited, null)).toBe('no limit');
    expect(remainingText(unset, null)).toBe('unknown');
    expect(remainingText(limited(30), null)).toBe('unknown'); // use could not be read
    expect(usageAgainst(null, limited(3))).toBe('unknown');
    expect(usageAgainst(2, unset)).toBe('2');
  });

  it('reads limit fields as empty, unlimited or a whole number', () => {
    expect(limitFieldValue('', 'x')).toBeNull();
    expect(limitFieldValue(' Unlimited ', 'x')).toBe('unlimited');
    expect(limitFieldValue('0', 'x')).toBe('unlimited');
    expect(limitFieldValue('45', 'x')).toBe(45);
    expect(() => limitFieldValue('-1', 'groq key 2 Requests / min')).toThrow('groq key 2 Requests / min');
    expect(() => limitFieldValue('lots', 'x')).toThrow('whole number');
    expect(() => limitFieldValue('2.5', 'x')).toThrow();
  });

  it('round-trips administrator limits for providers and all twelve keys', () => {
    const form = formFromSettings(settingsResponse);
    expect(form.key_slots).toHaveLength(12);
    expect(form.provider_limits.groq.rpm).toBe(''); // inherited, not copied into the overrides
    expect(limitPlaceholder(form, 'groq', 'rpm')).toBe('env: 30');
    expect(limitPlaceholder(form, 'gemini', 'rpm')).toBe('Not configured');
    expect(form.key_limits['groq#1']).toEqual({ max_concurrent: '', rpm: '3', tpm: '', daily_tokens: 'unlimited' });
    const edited = {
      ...form,
      provider_limits: { ...form.provider_limits, gemini: { ...form.provider_limits.gemini, tpm: '250000' } },
      key_limits: { ...form.key_limits, 'openrouter#3': { ...form.key_limits['openrouter#3'], max_concurrent: 'unlimited' } },
    };
    const out = overridesFromForm(edited);
    expect(out.provider_limits).toEqual({ gemini: { tpm: 250000 } });
    expect(out.key_limits).toEqual({ 'groq#1': { rpm: 3, daily_tokens: 'unlimited' }, 'openrouter#3': { max_concurrent: 'unlimited' } });
  });

  it('keeps stored limits of a key that is not configured now', () => {
    const form = formFromSettings({ ...settingsResponse, key_slots: [], admin_overrides: { provider_limits: {}, key_limits: { 'gemini#3': { rpm: 9 } } } });
    expect(overridesFromForm(form).key_limits).toEqual({ 'gemini#3': { rpm: 9 } });
  });
});
