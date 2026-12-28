import type {
  LlmLimitDetail,
  LlmLimitName,
  LlmLimitTable,
  LlmLimitValue,
  LlmProviderName,
  LlmResourceSettings,
  LlmResourceSettingsResponse,
  LlmRoutingStrategy,
  LlmSharedState,
} from '../../services/api';

export const PROVIDERS: LlmProviderName[] = ['groq', 'gemini', 'openrouter'];
export const PROVIDER_LABELS: Record<LlmProviderName, string> = { groq: 'Groq', gemini: 'Gemini', openrouter: 'OpenRouter' };
export const LIMIT_NAMES: LlmLimitName[] = ['max_concurrent', 'rpm', 'tpm', 'daily_tokens'];
export const LIMIT_LABELS: Record<LlmLimitName, string> = {
  max_concurrent: 'Concurrent calls',
  rpm: 'Requests / min',
  tpm: 'Tokens / min',
  daily_tokens: 'Tokens / day',
};
export const STRATEGIES: LlmRoutingStrategy[] = ['priority', 'adaptive', 'scored'];
export const PRIORITY_LABELS = ['low', 'normal', 'high'];

const EVENT_LABELS: Record<string, string> = {
  exhausted: 'No capacity',
  user_limit: 'User limit reached',
  queue_rejected: 'Queue refused',
  fallback_answer: 'Fallback answer',
};
const REASON_LABELS: Record<string, string> = {
  not_temporary: 'every provider blocked for long (rejected keys, daily quota)',
  retries_exhausted: 'still no capacity after waiting',
  no_capacity_after_wait: 'still no capacity after waiting',
  queue_timeout: 'waited too long in the queue',
  queue_disabled: 'queue switched off',
  cancelled: 'cancelled by the user',
  user_queue_full: "user's queue full",
  queue_full: 'queue full',
  user_concurrency: 'too many answers at once',
  global_concurrency: 'service busy',
  user_daily_tokens: 'daily tokens used up',
  user_monthly_tokens: 'monthly tokens used up',
  provider_concurrency: 'provider concurrency full',
  fair_share: "user's fair share reached",
  requests_per_minute: 'requests per minute reached',
  tokens_per_minute: 'tokens per minute reached',
  daily_tokens: 'provider daily tokens reached',
  key_concurrency: 'key concurrency full',
  key_requests_per_minute: 'key requests per minute reached',
  key_tokens_per_minute: 'key tokens per minute reached',
  key_daily_tokens: 'key daily tokens reached',
  provider_disabled: 'provider disabled',
};

export const count = (value: number | null | undefined): string => (value == null ? '—' : value.toLocaleString('en-US'));

/** A per-user limit or default, where 0 / empty means no limit. */
export const limitText = (value: number | null | undefined): string => (value ? value.toLocaleString('en-US') : 'no limit');

export const NOT_CONFIGURED = 'Not configured';
export const UNLIMITED_TEXT = 'Unlimited';

/** Which of the three states a provider/key limit is in; `legacy` is the plain number older backends send. */
export function limitDetail(detail: LlmLimitDetail | undefined, legacy?: number | null): LlmLimitDetail {
  if (detail) return detail;
  return legacy ? { state: 'limited', value: legacy, source: null } : { state: 'not_configured', value: null, source: null };
}

/** "30", "Unlimited" (explicitly no limit) or "Not configured" (nothing enforced; the provider's own quota is unknown). */
export function limitStateText(detail: LlmLimitDetail | undefined, legacy?: number | null): string {
  const d = limitDetail(detail, legacy);
  if (d.state === 'limited' && d.value != null) return count(d.value);
  return d.state === 'unlimited' ? UNLIMITED_TEXT : NOT_CONFIGURED;
}

export function sourceText(detail: LlmLimitDetail | undefined): string {
  if (!detail?.source) return '';
  return detail.source === 'admin' ? 'set by an administrator' : 'from the environment';
}

/** What is left of a limit: "12 left", "no limit" (unlimited) or "unknown" (not configured, or the use could not be read). */
export function remainingText(detail: LlmLimitDetail | undefined, remaining: number | null | undefined, legacy?: number | null): string {
  const d = limitDetail(detail, legacy);
  if (d.state === 'unlimited') return 'no limit';
  if (d.state === 'not_configured' || remaining == null) return 'unknown';
  return `${count(remaining)} left`;
}

/** Use against a limit: "2 / 3 (67%)" when limited, the plain use otherwise, "unknown" when it could not be read. */
export function usageAgainst(used: number | null | undefined, detail: LlmLimitDetail | undefined, legacy?: number | null): string {
  if (used == null) return 'unknown';
  const d = limitDetail(detail, legacy);
  return usageOf(used, d.state === 'limited' ? d.value : null);
}

export const eventLabel = (kind: string): string => EVENT_LABELS[kind] ?? kind.replace(/_/g, ' ');
export const reasonLabel = (reason: string | null | undefined): string =>
  reason ? REASON_LABELS[reason] ?? reason.replace(/_/g, ' ') : '';

export function waitText(seconds: number): string {
  if (seconds <= 0) return '';
  if (seconds < 90) return `${Math.ceil(seconds)} s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} min`;
  return `${Math.round(seconds / 3600)} h`;
}

/** "used / limit" with the share, or just the use when no limit is set. */
export function usageOf(used: number, limit: number | null | undefined): string {
  if (!limit) return count(used);
  return `${count(used)} / ${count(limit)} (${Math.min(999, Math.round((used / limit) * 100))}%)`;
}

export interface SettingsForm {
  user_daily_tokens: string;
  user_monthly_tokens: string;
  user_max_concurrent: string;
  global_max_concurrent: string;
  request_token_estimate: string;
  fair_share: string;
  queue_enabled: boolean;
  queue_max_wait_seconds: string;
  queue_max_per_user: string;
  queue_max_size: string;
  queue_max_retries: string;
  routing_strategy: LlmRoutingStrategy;
  provider_priority: string;
  provider_enabled: Record<LlmProviderName, boolean>;
  /** The administrator's own values: '' = none (inherits the environment), 'unlimited', or a whole number. */
  provider_limits: Record<LlmProviderName, Record<LlmLimitName, string>>;
  key_limits: Record<string, Record<LlmLimitName, string>>;
  /** Configured keys (slot + label, never the key) and the inherited value shown when a field is empty. Not sent. */
  key_slots: { slot: string; label: string; provider: LlmProviderName }[];
  inherited: Record<string, Record<LlmLimitName, string>>;
}

const NUMBER_FIELDS = [
  'user_daily_tokens',
  'user_monthly_tokens',
  'user_max_concurrent',
  'global_max_concurrent',
  'request_token_estimate',
  'fair_share',
  'queue_max_wait_seconds',
  'queue_max_per_user',
  'queue_max_size',
  'queue_max_retries',
] as const;

const valueText = (value: LlmLimitValue | undefined): string =>
  value === 'unlimited' ? 'unlimited' : typeof value === 'number' && value > 0 ? String(value) : value === 0 ? 'unlimited' : '';

function limitRow(table: LlmLimitTable | undefined, scope: string): Record<LlmLimitName, string> {
  const row = {} as Record<LlmLimitName, string>;
  for (const name of LIMIT_NAMES) row[name] = valueText(table?.[scope]?.[name]);
  return row;
}

/** Placeholder for an empty field: the environment's value, or "Not configured". */
const inheritedText = (value: string): string => (value === '' ? NOT_CONFIGURED : `env: ${value}`);

/**
 * The form from the settings. With the full response the limit fields hold only the administrators' own values
 * (empty = inherited from the environment, shown as the placeholder); with only the effective settings (older
 * backends) they hold the effective values.
 */
export function formFromSettings(settings: LlmResourceSettings | LlmResourceSettingsResponse): SettingsForm {
  const response = 'effective' in settings ? settings : null;
  const s = response ? response.effective : (settings as LlmResourceSettings);
  const own = response?.admin_overrides;
  const limits = {} as SettingsForm['provider_limits'];
  const enabled = {} as SettingsForm['provider_enabled'];
  const inherited: SettingsForm['inherited'] = {};
  const keySlots = response?.key_slots ?? [];
  for (const p of PROVIDERS) {
    enabled[p] = s.provider_enabled[p] ?? true;
    limits[p] = limitRow(own ? own.provider_limits : s.provider_limits, p);
    inherited[p] = limitRow(response?.environment.provider_limits, p);
  }
  const keyLimits: SettingsForm['key_limits'] = {};
  for (const k of keySlots) {
    keyLimits[k.slot] = limitRow(own ? own.key_limits : s.key_limits, k.slot);
    inherited[`key:${k.slot}`] = limitRow(response?.environment.key_limits, k.slot);
  }
  // Stored limits of a key that is not configured right now are kept (sent back unchanged on save).
  for (const slot of Object.keys(own?.key_limits ?? {})) keyLimits[slot] ??= limitRow(own?.key_limits, slot);
  const form = {
    queue_enabled: s.queue_enabled,
    routing_strategy: s.routing_strategy,
    provider_priority: s.provider_priority.join(', '),
    provider_enabled: enabled,
    provider_limits: limits,
    key_limits: keyLimits,
    key_slots: keySlots,
    inherited,
  } as SettingsForm;
  for (const name of NUMBER_FIELDS) form[name] = String(s[name]);
  return form;
}

/** Placeholder of an empty limit field (provider "groq" or key "key:groq#1"). */
export const limitPlaceholder = (form: SettingsForm, scope: string, name: LlmLimitName): string =>
  inheritedText(form.inherited[scope]?.[name] ?? '');

/** One limit field -> stored value: '' = no administrator value (null), 'unlimited' (or 0), or a whole number > 0. */
export function limitFieldValue(raw: string, label: string): LlmLimitValue | null {
  const text = raw.trim().toLowerCase();
  if (text === '') return null;
  if (text === 'unlimited') return 'unlimited';
  const value = Number(text);
  if (!Number.isInteger(value) || value < 0) throw new Error(`${label} must be a whole number, "unlimited" or empty`);
  return value === 0 ? 'unlimited' : value;
}

function limitsFromRows(
  rows: Record<string, Record<LlmLimitName, string>>,
  label: (scope: string) => string,
): Record<string, Partial<Record<LlmLimitName, LlmLimitValue>>> {
  const out: Record<string, Partial<Record<LlmLimitName, LlmLimitValue>>> = {};
  for (const [scope, row] of Object.entries(rows)) {
    const values: Partial<Record<LlmLimitName, LlmLimitValue>> = {};
    for (const name of LIMIT_NAMES) {
      const value = limitFieldValue(row[name] ?? '', `${label(scope)} ${LIMIT_LABELS[name]}`);
      if (value !== null) values[name] = value;
    }
    if (Object.keys(values).length) out[scope] = values;
  }
  return out;
}

/**
 * The overrides to store, from the form. Throws Error with a readable message for invalid input; the server
 * validates again. An empty limit field is not stored (the environment's value, or "not configured", applies).
 */
export function overridesFromForm(form: SettingsForm): Partial<Record<keyof LlmResourceSettings, unknown>> {
  const out: Partial<Record<keyof LlmResourceSettings, unknown>> = {};
  for (const name of NUMBER_FIELDS) {
    const raw = form[name].trim();
    const value = Number(raw);
    if (raw === '' || !Number.isFinite(value) || value < 0) throw new Error(`${name.replace(/_/g, ' ')} must be a number of 0 or more`);
    if (name === 'fair_share' && value > 1) throw new Error('fair share must be between 0 and 1');
    out[name] = name === 'fair_share' || name === 'queue_max_wait_seconds' ? value : Math.round(value);
  }
  out.queue_enabled = form.queue_enabled;
  out.routing_strategy = form.routing_strategy;
  const priority = form.provider_priority
    .split(',')
    .map((p) => p.trim().toLowerCase())
    .filter(Boolean);
  for (const p of priority) if (!PROVIDERS.includes(p as LlmProviderName)) throw new Error(`unknown provider in priority: ${p}`);
  if (new Set(priority).size !== priority.length) throw new Error('provider priority lists a provider twice');
  out.provider_priority = priority;
  out.provider_enabled = { ...form.provider_enabled };
  out.provider_limits = limitsFromRows(form.provider_limits, (p) => PROVIDER_LABELS[p as LlmProviderName] ?? p);
  const labels = Object.fromEntries(form.key_slots.map((k) => [k.slot, k.label]));
  out.key_limits = limitsFromRows(form.key_limits, (slot) => labels[slot] ?? slot);
  return out;
}

/** Text field -> per-user limit: '' = the default (null), otherwise a whole number (0 = no limit). */
export function userLimitValue(raw: string): number | null {
  const text = raw.trim();
  if (text === '') return null;
  const value = Number(text);
  if (!Number.isInteger(value) || value < 0) throw new Error('limits must be whole numbers of 0 or more');
  return value;
}

/** How the limits are held: shared through Redis (and by how many workers), refused while Redis is down, or per worker. */
export function sharedStateText(state: LlmSharedState): string {
  if (state.mode === 'redis') {
    const workers = state.workers_sharing_limits;
    return `limits shared through Redis${workers ? ` by ${workers} worker${workers === 1 ? '' : 's'}` : ''}`;
  }
  if (state.mode === 'refusing_new_answers') return 'Redis unreachable: new answers are refused until it is back';
  return 'limits are per worker (set REDIS_URL to share them)';
}
