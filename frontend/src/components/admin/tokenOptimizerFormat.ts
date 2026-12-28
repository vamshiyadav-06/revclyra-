import type { TokenBudgetProfile, TokenOptimizerConfig, TokenProfileName } from '../../services/api';

export const PROFILE_NAMES: TokenProfileName[] = ['SIMPLE', 'MEDIUM', 'COMPLEX'];
export const BUDGET_FIELDS: (keyof TokenBudgetProfile)[] = [
  'total', 'system', 'summary', 'history', 'memory', 'rag', 'question', 'overhead', 'output', 'rag_chunks', 'rag_chunk_tokens',
];
export const SECTION_LABELS: Record<string, string> = {
  system: 'System prompt',
  fixed_instructions: 'Fixed instructions (system + task scaffolding)',
  question: 'Current question',
  rag: 'Retrieved context (RAG / GitHub / web)',
  history: 'Recent conversation',
  memory: 'Recalled memory',
  summary: 'Conversation summary',
};
export const REASON_LABELS: Record<string, string> = {
  shadow: 'shadow mode (measured only)',
  no_gain: 'no saving possible',
  optimizer_error: 'optimizer error (original sent)',
  unknown: 'unknown',
};

export const tokens = (value: number | null | undefined) =>
  value === null || value === undefined ? '—' : Math.round(value).toLocaleString('en-US');

export const percent = (part: number, whole: number) => (whole > 0 ? `${((100 * part) / whole).toFixed(1)}%` : '—');

export const usd = (value: number | null | undefined) =>
  value === null || value === undefined ? 'unpriced' : `$${value < 0.01 && value > 0 ? value.toFixed(6) : value.toFixed(4)}`;

export const ratioText = (ratio: { median_ratio: number; min_ratio: number; max_ratio: number; calls: number } | null) =>
  ratio
    ? `actual/estimated median ${ratio.median_ratio.toFixed(3)} (range ${ratio.min_ratio.toFixed(3)}–${ratio.max_ratio.toFixed(3)}, ${ratio.calls} calls)`
    : 'no provider-reported usage yet';

export const hitRate = (cache: Record<string, number>, kind: string) => {
  const hit = cache[`${kind}_hit`] ?? 0;
  const miss = cache[`${kind}_miss`] ?? 0;
  return hit + miss ? `${hit} hit / ${miss} miss (${percent(hit, hit + miss)})` : 'no lookups';
};

export interface OptimizerForm {
  mode: TokenOptimizerConfig['mode'];
  rollout_percent: string;
  history_messages: string;
  rag_min_chunks: string;
  rag_max_chunks: string;
  rag_chunk_tokens: string;
  summary_max_tokens: string;
  output_reserve_tokens: string;
  strict_total: boolean;
  profiles: Record<TokenProfileName, Record<keyof TokenBudgetProfile, string>>;
}

export const formFromConfig = (config: TokenOptimizerConfig): OptimizerForm => ({
  mode: config.mode,
  rollout_percent: String(config.rollout_percent),
  history_messages: String(config.history_messages),
  rag_min_chunks: String(config.rag_min_chunks),
  rag_max_chunks: String(config.rag_max_chunks),
  rag_chunk_tokens: String(config.rag_chunk_tokens),
  summary_max_tokens: String(config.summary_max_tokens),
  output_reserve_tokens: String(config.output_reserve_tokens),
  strict_total: config.strict_total,
  profiles: Object.fromEntries(
    PROFILE_NAMES.map((name) => [name, Object.fromEntries(BUDGET_FIELDS.map((f) => [f, String(config.profiles[name][f])]))]),
  ) as OptimizerForm['profiles'],
});

const whole = (label: string, raw: string) => {
  const value = Number(raw);
  if (!Number.isInteger(value) || value < 0) throw new Error(`${label} must be a whole number`);
  return value;
};

/** The overrides to store; throws a readable error for an invalid field or a profile whose sections exceed its total. */
export const overridesFromForm = (form: OptimizerForm): Partial<TokenOptimizerConfig> => {
  const profiles = {} as Record<TokenProfileName, TokenBudgetProfile>;
  for (const name of PROFILE_NAMES) {
    const row = {} as TokenBudgetProfile;
    for (const field of BUDGET_FIELDS) row[field] = whole(`${name} ${field}`, form.profiles[name][field]);
    const limits = new Set(['total', 'output', 'rag_chunks', 'rag_chunk_tokens']);
    const used = BUDGET_FIELDS.filter((f) => !limits.has(f)).reduce((sum, f) => sum + row[f], 0);
    if (used > row.total) throw new Error(`${name}: the sections add up to ${used}, more than the total ${row.total}`);
    profiles[name] = row;
  }
  return {
    mode: form.mode,
    rollout_percent: whole('Rollout percent', form.rollout_percent),
    history_messages: whole('Recent messages kept', form.history_messages),
    rag_min_chunks: whole('Minimum chunks', form.rag_min_chunks),
    rag_max_chunks: whole('Maximum chunks', form.rag_max_chunks),
    rag_chunk_tokens: whole('Tokens per chunk', form.rag_chunk_tokens),
    summary_max_tokens: whole('Summary token limit', form.summary_max_tokens),
    output_reserve_tokens: whole('Output reserve', form.output_reserve_tokens),
    strict_total: form.strict_total,
    profiles,
  };
};
