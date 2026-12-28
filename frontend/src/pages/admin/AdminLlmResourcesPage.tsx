import { useCallback, useEffect, useState } from 'react';
import { Gauge, RefreshCw, Save } from 'lucide-react';
import {
  apiDeleteLlmUserLimits,
  apiGetLlmResourceRouting,
  apiGetLlmResourceSettings,
  apiGetLlmResourceUsers,
  apiGetLlmResources,
  apiPutLlmResourceSettings,
  apiPutLlmUserLimits,
} from '../../services/api';
import type {
  LlmLimitName,
  LlmResourceKey,
  LlmResourceProvider,
  LlmResourceRouting,
  LlmResourceSettings,
  LlmResourceSettingsResponse,
  LlmResourceUser,
  LlmResourceUsers,
  LlmResourcesOverview,
} from '../../services/api';
import { ago } from '../../components/admin/llmProvidersFormat';
import {
  LIMIT_LABELS,
  LIMIT_NAMES,
  PRIORITY_LABELS,
  PROVIDERS,
  PROVIDER_LABELS,
  STRATEGIES,
  count,
  eventLabel,
  formFromSettings,
  limitPlaceholder,
  limitStateText,
  limitText,
  overridesFromForm,
  reasonLabel,
  remainingText,
  sharedStateText,
  sourceText,
  usageAgainst,
  usageOf,
  userLimitValue,
  waitText,
  type SettingsForm,
} from '../../components/admin/llmResourcesFormat';
import '../../components/organisation/organisation.css';

interface Props {
  /** Preloaded responses (tests); the page fetches them when omitted. */
  initialOverview?: LlmResourcesOverview;
  initialUsers?: LlmResourceUsers;
  initialRouting?: LlmResourceRouting;
  initialSettings?: LlmResourceSettings | LlmResourceSettingsResponse;
}

/** Key limit field -> the live counter it is checked against. */
const KEY_USAGE: Record<LlmLimitName, 'in_flight' | 'requests_this_minute' | 'tokens_this_minute' | 'tokens_today'> = {
  max_concurrent: 'in_flight',
  rpm: 'requests_this_minute',
  tpm: 'tokens_this_minute',
  daily_tokens: 'tokens_today',
};

function ProviderLimitCell({ p, name }: { p: LlmResourceProvider; name: LlmLimitName }) {
  const detail = p.limit_details?.[name];
  const source = sourceText(detail);
  return (
    <td className="num" data-limit-state={detail?.state ?? (p.limits[name] ? 'limited' : 'not_configured')}>
      {limitStateText(detail, p.limits[name])}
      {source && <small>{source}</small>}
    </td>
  );
}

function KeyQuotaCell({ k, name }: { k: LlmResourceKey; name: LlmLimitName }) {
  const detail = k.limits?.[name];
  const used = k.usage ? k.usage[KEY_USAGE[name]] : undefined;
  const source = sourceText(detail);
  return (
    <td className="num" data-limit-state={detail?.state ?? 'not_configured'}>
      {usageAgainst(used, detail)}
      <small>
        {detail?.state === 'limited' ? remainingText(detail, k.remaining?.[name]) : limitStateText(detail)}
        {source && ` · ${source}`}
      </small>
    </td>
  );
}

const KEY_BADGE: Record<string, string> = {
  available: 'org-badge org-badge-active',
  cooling_down: 'org-badge org-badge-warn',
  rejected: 'org-badge org-badge-danger',
};

const errorText = (err: unknown, fallback: string) => (err instanceof Error ? err.message : fallback);

export function AdminLlmResourcesPage({ initialOverview, initialUsers, initialRouting, initialSettings }: Props = {}) {
  const [overview, setOverview] = useState<LlmResourcesOverview | null>(initialOverview ?? null);
  const [users, setUsers] = useState<LlmResourceUsers | null>(initialUsers ?? null);
  const [routing, setRouting] = useState<LlmResourceRouting | null>(initialRouting ?? null);
  const [form, setForm] = useState<SettingsForm | null>(initialSettings ? formFromSettings(initialSettings) : null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    () =>
      Promise.all([apiGetLlmResources(), apiGetLlmResourceUsers(), apiGetLlmResourceRouting(24), apiGetLlmResourceSettings()]).then(
        ([o, u, r, s]) => {
          setOverview(o);
          setUsers(u);
          setRouting(r);
          setForm(formFromSettings(s));
          setError(null);
        },
        (err: unknown) => setError(errorText(err, 'Failed to load LLM resources')),
      ),
    [],
  );

  useEffect(() => {
    if (initialOverview) return;
    load();
  }, [initialOverview, load]);

  const saveSettings = async () => {
    if (!form) return;
    setNotice(null);
    let overrides;
    try {
      overrides = overridesFromForm(form);
    } catch (err) {
      setError(errorText(err, 'Invalid settings'));
      return;
    }
    setBusy(true);
    try {
      const saved = await apiPutLlmResourceSettings(overrides);
      setForm(formFromSettings(saved));
      setNotice('Settings saved. Every backend worker applies them within a few seconds.');
      setError(null);
      await load();
    } catch (err) {
      setError(errorText(err, 'Could not save the settings'));
    } finally {
      setBusy(false);
    }
  };

  const now = overview?.generated_at ?? 0;
  const set = <K extends keyof SettingsForm>(name: K, value: SettingsForm[K]) => setForm((f) => (f ? { ...f, [name]: value } : f));

  return (
    <div className="adm-panel" aria-labelledby="llm-resources-title">
      <h3 className="adm-panel-title" id="llm-resources-title">
        <Gauge size={18} aria-hidden="true" /> LLM resources &amp; quotas
      </h3>
      <div className="llm-toolbar">
        <button type="button" className="adm-btn adm-btn-sm" onClick={() => void load()} disabled={busy}>
          <RefreshCw aria-hidden="true" /> Refresh
        </button>
        {overview && (
          <span className="adm-dl-hint">
            Strategy {overview.routing_strategy} · queue {overview.queue.size} waiting
            {overview.queue.enabled ? '' : ' (queue off)'} · {overview.stats.global_in_flight} answers running
            {overview.shared_state ? ` · ${sharedStateText(overview.shared_state)}` :
              !overview.state_shared_across_workers && ' · state is per worker (set REDIS_URL to share limits)'}
            {!overview.shared_state?.required && overview.redis_fallbacks && overview.redis_fallbacks.count > 0 &&
              ` · Redis was unreachable ${overview.redis_fallbacks.count}× (limits were per worker for 10 s each time, last ${ago(overview.redis_fallbacks.last_at, now)})`}
          </span>
        )}
      </div>
      {notice && <p className="adm-dl-hint" role="status">{notice}</p>}
      {error && <p className="org-alert" role="alert">{error}</p>}
      {!overview && !error && (
        <div className="adm-skeleton-list" role="status" aria-label="Loading LLM resources">
          <span className="adm-skeleton" />
          <span className="adm-skeleton" />
        </div>
      )}

      {overview && (
        <section aria-labelledby="llm-res-providers">
          <h4 id="llm-res-providers">Providers</h4>
          <div className="org-table-wrap">
            <table className="org-table" aria-label="Provider capacity">
              <thead>
                <tr>
                  <th scope="col">Provider</th>
                  <th scope="col">Keys available</th>
                  <th scope="col" className="num">Calls running</th>
                  {LIMIT_NAMES.map((name) => (
                    <th key={name} scope="col" className="num">{LIMIT_LABELS[name]}</th>
                  ))}
                  <th scope="col">Quota groups (this minute · today)</th>
                  <th scope="col">Circuit</th>
                </tr>
              </thead>
              <tbody>
                {overview.providers.map((p) => (
                  <tr key={p.provider} data-provider={p.provider}>
                    <td>
                      <strong>{PROVIDER_LABELS[p.provider]}</strong>
                      <small>{p.enabled ? p.models.join(', ') || 'no models' : 'disabled by an administrator'}</small>
                    </td>
                    <td>{p.configured ? `${p.keys_available} of ${p.keys.length}` : 'no key'}</td>
                    <td className="num">
                      {usageOf(p.in_flight, p.limits.max_concurrent)}
                      {p.users > 0 && <small>{p.users} user{p.users === 1 ? '' : 's'}</small>}
                    </td>
                    {LIMIT_NAMES.map((name) => (
                      <ProviderLimitCell key={name} p={p} name={name} />
                    ))}
                    <td>
                      {p.quota_groups.map((g) => (
                        <small key={g.group}>
                          {g.group}: {usageAgainst(g.requests_this_minute, p.limit_details?.rpm, p.limits.rpm)} req (
                          {remainingText(p.limit_details?.rpm, g.remaining.rpm, p.limits.rpm)}),{' '}
                          {usageAgainst(g.tokens_this_minute, p.limit_details?.tpm, p.limits.tpm)} tok (
                          {remainingText(p.limit_details?.tpm, g.remaining.tpm, p.limits.tpm)}) ·{' '}
                          {usageAgainst(g.tokens_today, p.limit_details?.daily_tokens, p.limits.daily_tokens)} tok today (
                          {remainingText(p.limit_details?.daily_tokens, g.remaining.daily_tokens, p.limits.daily_tokens)}) ·{' '}
                          {g.keys.join(', ') || 'no keys'}
                        </small>
                      ))}
                    </td>
                    <td>{p.circuit.state}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <h4>API keys</h4>
          <div className="org-table-wrap">
            <table className="org-table" aria-label="API keys">
              <thead>
                <tr>
                  <th scope="col">Key</th>
                  <th scope="col">Status</th>
                  <th scope="col">Last success</th>
                  <th scope="col">Last failure</th>
                  <th scope="col" className="num">OK / failed</th>
                  <th scope="col">Quota group</th>
                </tr>
              </thead>
              <tbody>
                {overview.providers.flatMap((p) =>
                  p.keys.map((k) => (
                    <tr key={k.slot}>
                      <td>{k.label}</td>
                      <td>
                        <span className={KEY_BADGE[k.state] ?? 'org-badge'}>{k.state.replace(/_/g, ' ')}</span>
                        {k.cooldown_seconds > 0 && <small>back in {waitText(k.cooldown_seconds)}</small>}
                      </td>
                      <td>{ago(k.last_success_at, now)}</td>
                      <td>
                        {ago(k.last_failure_at, now)}
                        {k.last_failure_category && <small>{k.last_failure_category.replace(/_/g, ' ')}</small>}
                      </td>
                      <td className="num">
                        {count(k.successes)} / {count(k.failures)}
                      </td>
                      <td>{k.quota_group}</td>
                    </tr>
                  )),
                )}
              </tbody>
            </table>
          </div>
          <h4>Per-key quota</h4>
          <div className="org-table-wrap">
            <table className="org-table" aria-label="Per-key quota">
              <thead>
                <tr>
                  <th scope="col">Key</th>
                  {LIMIT_NAMES.map((name) => (
                    <th key={name} scope="col" className="num">{LIMIT_LABELS[name]}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {overview.providers.flatMap((p) =>
                  p.keys.map((k) => (
                    <tr key={k.slot} data-slot={k.slot}>
                      <td>{k.label}</td>
                      {LIMIT_NAMES.map((name) => (
                        <KeyQuotaCell key={name} k={k} name={name} />
                      ))}
                    </tr>
                  )),
                )}
              </tbody>
            </table>
          </div>
          <ul className="adm-dl-hint">
            <li>
              Not configured: no limit is enforced here and the provider&apos;s own quota is unknown. Unlimited: an
              administrator or the environment explicitly set no limit. Use this minute and today is counted by this
              application across every backend worker.
            </li>
            {overview.notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </section>
      )}

      {routing && (
        <section aria-labelledby="llm-res-routing">
          <h4 id="llm-res-routing">Routing (last {routing.hours} h)</h4>
          <p className="adm-dl-hint">
            {count(routing.requests)} answers · {routing.avg_calls_per_request ?? '—'} provider calls per answer · queue{' '}
            {routing.queue_size} waiting
          </p>
          <div className="org-table-wrap">
            <table className="org-table" aria-label="Routing by provider">
              <thead>
                <tr>
                  <th scope="col">Provider</th>
                  <th scope="col" className="num">Calls</th>
                  <th scope="col" className="num">Successes</th>
                  <th scope="col" className="num">Failures</th>
                  <th scope="col" className="num">Fallback answers</th>
                  <th scope="col" className="num">Avg latency</th>
                </tr>
              </thead>
              <tbody>
                {routing.providers.map((p) => (
                  <tr key={p.provider}>
                    <td>{PROVIDER_LABELS[p.provider] ?? p.provider}</td>
                    <td className="num">{count(p.calls)}</td>
                    <td className="num">{count(p.successes)}</td>
                    <td className="num">{count(p.failures)}</td>
                    <td className="num">{count(p.fallback_answers)}</td>
                    <td className="num">{p.avg_latency_ms == null ? '—' : `${Math.round(p.avg_latency_ms)} ms`}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {routing.event_counts.length > 0 && (
            <ul aria-label="Resource events">
              {routing.event_counts.map((e) => (
                <li key={`${e.kind}-${e.reason}`}>
                  {eventLabel(e.kind)}
                  {e.reason ? ` — ${reasonLabel(e.reason)}` : ''}: {count(e.count)}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {users && (
        <section aria-labelledby="llm-res-users">
          <h4 id="llm-res-users">Users this month</h4>
          <p className="adm-dl-hint">
            Defaults: {limitText(users.defaults.daily_tokens)} tokens a day, {limitText(users.defaults.monthly_tokens)} a month,{' '}
            {limitText(users.defaults.max_concurrent)} answers at once. Empty field = default, 0 = no limit.
          </p>
          <div className="org-table-wrap">
            <table className="org-table" aria-label="User usage">
              <thead>
                <tr>
                  <th scope="col">User</th>
                  <th scope="col" className="num">Calls</th>
                  <th scope="col" className="num">Tokens in / out</th>
                  <th scope="col" className="num">Today</th>
                  <th scope="col" className="num">This month</th>
                  <th scope="col" className="num">Running</th>
                  <th scope="col">Limits</th>
                </tr>
              </thead>
              <tbody>
                {users.users.map((u) => (
                  <UserRow key={u.user_id} user={u} onSaved={load} onError={setError} />
                ))}
                {users.users.length === 0 && (
                  <tr>
                    <td colSpan={7}>No usage recorded this month.</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {form && (
        <section aria-labelledby="llm-res-settings">
          <h4 id="llm-res-settings">Controls</h4>
          <div className="llm-settings-grid">
            {(
              [
                ['user_daily_tokens', 'Tokens per user per day (0 = no limit)'],
                ['user_monthly_tokens', 'Tokens per user per month (0 = no limit)'],
                ['user_max_concurrent', 'Answers per user at once (0 = no limit)'],
                ['global_max_concurrent', 'Answers for everyone at once (0 = no limit)'],
                ['request_token_estimate', 'Tokens reserved per answer while it runs'],
                ['fair_share', "Largest share of a provider's slots per user (0–1)"],
                ['queue_max_wait_seconds', 'Longest wait in the queue (seconds)'],
                ['queue_max_per_user', 'Waiting answers per user'],
                ['queue_max_size', 'Waiting answers in total'],
                ['queue_max_retries', 'Retries after waiting'],
              ] as const
            ).map(([name, text]) => (
              <label key={name}>
                {text}
                <input inputMode="decimal" value={form[name]} onChange={(e) => set(name, e.target.value)} />
              </label>
            ))}
            <label>
              <input type="checkbox" checked={form.queue_enabled} onChange={(e) => set('queue_enabled', e.target.checked)} /> Wait
              queue on
            </label>
            <label>
              Routing strategy
              <select value={form.routing_strategy} onChange={(e) => set('routing_strategy', e.target.value as SettingsForm['routing_strategy'])}>
                {STRATEGIES.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Provider priority (comma separated, first = preferred; empty = configured order)
              <input value={form.provider_priority} onChange={(e) => set('provider_priority', e.target.value)} />
            </label>
          </div>
          <div className="org-table-wrap">
            <table className="org-table" aria-label="Provider limits">
              <thead>
                <tr>
                  <th scope="col">Provider</th>
                  <th scope="col">Enabled</th>
                  {LIMIT_NAMES.map((name) => (
                    <th key={name} scope="col">{LIMIT_LABELS[name]}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {PROVIDERS.map((p) => (
                  <tr key={p}>
                    <td>{PROVIDER_LABELS[p]}</td>
                    <td>
                      <input
                        type="checkbox"
                        aria-label={`${PROVIDER_LABELS[p]} enabled`}
                        checked={form.provider_enabled[p]}
                        onChange={(e) => set('provider_enabled', { ...form.provider_enabled, [p]: e.target.checked })}
                      />
                    </td>
                    {LIMIT_NAMES.map((name) => (
                      <td key={name}>
                        <input
                          aria-label={`${PROVIDER_LABELS[p]} ${LIMIT_LABELS[name]}`}
                          placeholder={limitPlaceholder(form, p, name)}
                          value={form.provider_limits[p][name]}
                          onChange={(e) =>
                            set('provider_limits', { ...form.provider_limits, [p]: { ...form.provider_limits[p], [name]: e.target.value } })
                          }
                        />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {form.key_slots.length > 0 && (
            <div className="org-table-wrap">
              <table className="org-table" aria-label="Key limits">
                <thead>
                  <tr>
                    <th scope="col">Key</th>
                    {LIMIT_NAMES.map((name) => (
                      <th key={name} scope="col">{LIMIT_LABELS[name]}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {form.key_slots.map((k) => (
                    <tr key={k.slot}>
                      <td>{k.label}</td>
                      {LIMIT_NAMES.map((name) => (
                        <td key={name}>
                          <input
                            aria-label={`${k.label} ${LIMIT_LABELS[name]}`}
                            placeholder={limitPlaceholder(form, `key:${k.slot}`, name)}
                            value={form.key_limits[k.slot]?.[name] ?? ''}
                            onChange={(e) =>
                              set('key_limits', {
                                ...form.key_limits,
                                [k.slot]: { ...(form.key_limits[k.slot] ?? { max_concurrent: '', rpm: '', tpm: '', daily_tokens: '' }), [name]: e.target.value },
                              })
                            }
                          />
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <p className="adm-dl-hint">
            Each field takes a whole number, &quot;unlimited&quot;, or nothing. Empty = no administrator value: the environment&apos;s
            value applies (shown greyed), otherwise the limit is not configured. Enter only limits you know from the
            provider: none is assumed. Provider limits apply per quota group (keys share their provider&apos;s group unless
            LLM_KEY_QUOTA_GROUPS says otherwise); key limits apply to that one key, on top of its provider&apos;s.
          </p>
          <button type="button" className="adm-btn adm-btn-sm" onClick={() => void saveSettings()} disabled={busy}>
            <Save aria-hidden="true" /> {busy ? 'Saving…' : 'Save controls'}
          </button>
        </section>
      )}
    </div>
  );
}

function UserRow({ user, onSaved, onError }: { user: LlmResourceUser; onSaved: () => Promise<void>; onError: (m: string) => void }) {
  const [editing, setEditing] = useState(false);
  const [daily, setDaily] = useState('');
  const [monthly, setMonthly] = useState('');
  const [concurrent, setConcurrent] = useState('');
  const [priority, setPriority] = useState(user.limits.priority);

  const save = async () => {
    try {
      await apiPutLlmUserLimits(user.user_id, {
        daily_tokens: userLimitValue(daily),
        monthly_tokens: userLimitValue(monthly),
        max_concurrent: userLimitValue(concurrent),
        priority,
      });
      setEditing(false);
      await onSaved();
    } catch (err) {
      onError(errorText(err, 'Could not save the limits'));
    }
  };

  const reset = async () => {
    try {
      await apiDeleteLlmUserLimits(user.user_id);
      await onSaved();
    } catch (err) {
      onError(errorText(err, 'Could not reset the limits'));
    }
  };

  return (
    <tr data-user={user.user_id}>
      <td>
        <strong>{user.name || user.email || user.user_id}</strong>
        <small>
          {user.email && user.name ? user.email : ''} {user.is_admin ? '· admin' : ''} · priority {user.priority_label}
        </small>
        {user.approaching_limit && <span className="org-badge org-badge-warn">near limit</span>}
      </td>
      <td className="num">
        {count(user.calls)}
        {user.failures > 0 && <small>{count(user.failures)} failed</small>}
      </td>
      <td className="num">
        {count(user.input_tokens)} / {count(user.output_tokens)}
      </td>
      <td className="num">
        {usageOf(user.day_tokens, user.limits.daily_tokens)}
        {user.remaining_today != null && <small>{count(user.remaining_today)} left</small>}
      </td>
      <td className="num">
        {usageOf(user.month_tokens, user.limits.monthly_tokens)}
        {user.remaining_this_month != null && <small>{count(user.remaining_this_month)} left</small>}
      </td>
      <td className="num">{usageOf(user.in_flight, user.limits.max_concurrent)}</td>
      <td>
        {editing ? (
          <div className="llm-user-limits">
            <input aria-label="Daily tokens" placeholder="day" value={daily} onChange={(e) => setDaily(e.target.value)} />
            <input aria-label="Monthly tokens" placeholder="month" value={monthly} onChange={(e) => setMonthly(e.target.value)} />
            <input aria-label="Answers at once" placeholder="at once" value={concurrent} onChange={(e) => setConcurrent(e.target.value)} />
            <select aria-label="Priority" value={priority} onChange={(e) => setPriority(Number(e.target.value))}>
              {PRIORITY_LABELS.map((label, value) => (
                <option key={label} value={value}>
                  {label}
                </option>
              ))}
            </select>
            <button type="button" className="adm-btn adm-btn-sm" onClick={() => void save()}>
              Save
            </button>
            <button type="button" className="adm-btn adm-btn-sm" onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        ) : (
          <>
            <small>{user.has_own_limits ? 'own limits' : 'defaults'}</small>
            <button type="button" className="adm-btn adm-btn-sm" onClick={() => setEditing(true)}>
              Edit
            </button>
            {user.has_own_limits && (
              <button type="button" className="adm-btn adm-btn-sm" onClick={() => void reset()}>
                Use defaults
              </button>
            )}
          </>
        )}
      </td>
    </tr>
  );
}
