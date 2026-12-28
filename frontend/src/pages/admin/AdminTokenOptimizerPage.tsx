import { useCallback, useEffect, useState } from 'react';
import { Minimize2, RefreshCw, Save } from 'lucide-react';
import {
  apiGetTokenOptimizer,
  apiGetTokenOptimizerProviders,
  apiGetTokenOptimizerRequests,
  apiGetTokenOptimizerUsers,
  apiPutTokenOptimizerSettings,
} from '../../services/api';
import type { TokenOptimizerOverview, TokenProviderRow, TokenRequestRow, TokenUserRow } from '../../services/api';
import {
  BUDGET_FIELDS,
  PROFILE_NAMES,
  REASON_LABELS,
  SECTION_LABELS,
  formFromConfig,
  hitRate,
  overridesFromForm,
  percent,
  ratioText,
  tokens,
  usd,
  type OptimizerForm,
} from '../../components/admin/tokenOptimizerFormat';
import '../../components/organisation/organisation.css';

interface Props {
  /** Preloaded responses (tests); the page fetches them when omitted. */
  initialOverview?: TokenOptimizerOverview;
  initialProviders?: TokenProviderRow[];
  initialUsers?: TokenUserRow[];
  initialRequests?: TokenRequestRow[];
}

const errorText = (err: unknown, fallback: string) => (err instanceof Error ? err.message : fallback);

export function AdminTokenOptimizerPage({ initialOverview, initialProviders, initialUsers, initialRequests }: Props = {}) {
  const [days, setDays] = useState(7);
  const [overview, setOverview] = useState<TokenOptimizerOverview | null>(initialOverview ?? null);
  const [providers, setProviders] = useState<TokenProviderRow[]>(initialProviders ?? []);
  const [users, setUsers] = useState<TokenUserRow[]>(initialUsers ?? []);
  const [requests, setRequests] = useState<TokenRequestRow[]>(initialRequests ?? []);
  const [form, setForm] = useState<OptimizerForm | null>(initialOverview ? formFromConfig(initialOverview.config) : null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(
    (window = days) =>
      Promise.all([
        apiGetTokenOptimizer(window),
        apiGetTokenOptimizerProviders(window),
        apiGetTokenOptimizerUsers(window),
        apiGetTokenOptimizerRequests(window, 30),
      ]).then(
        ([o, p, u, r]) => {
          setOverview(o);
          setProviders(p.items);
          setUsers(u.items);
          setRequests(r.items);
          setForm(formFromConfig(o.config));
          setError(null);
        },
        (err: unknown) => setError(errorText(err, 'Failed to load token optimizer data')),
      ),
    [days],
  );

  useEffect(() => {
    if (initialOverview) return;
    load();
  }, [initialOverview, load]);

  const save = async () => {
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
      const saved = await apiPutTokenOptimizerSettings(overrides);
      setForm(formFromConfig(saved.effective));
      setNotice('Settings saved. Every backend worker applies them within about 10 seconds.');
      setError(null);
      await load();
    } catch (err) {
      setError(errorText(err, 'Could not save the settings'));
    } finally {
      setBusy(false);
    }
  };

  const set = <K extends keyof OptimizerForm>(name: K, value: OptimizerForm[K]) => setForm((f) => (f ? { ...f, [name]: value } : f));
  const setBudget = (profile: keyof OptimizerForm['profiles'], field: string, value: string) =>
    setForm((f) => (f ? { ...f, profiles: { ...f.profiles, [profile]: { ...f.profiles[profile], [field]: value } } } : f));

  const s = overview?.summary;

  return (
    <div className="adm-panel" aria-labelledby="token-opt-title">
      <h3 className="adm-panel-title" id="token-opt-title">
        <Minimize2 size={18} aria-hidden="true" /> Token Optimizer
      </h3>
      <div className="llm-toolbar">
        <label>
          Window{' '}
          <select
            value={days}
            onChange={(e) => {
              const value = Number(e.target.value);
              setDays(value);
              void load(value);
            }}
          >
            {[1, 7, 30, 90].map((d) => (
              <option key={d} value={d}>{d === 1 ? 'last 24 hours' : `last ${d} days`}</option>
            ))}
          </select>
        </label>
        <button type="button" className="adm-btn adm-btn-sm" onClick={() => void load()} disabled={busy}>
          <RefreshCw aria-hidden="true" /> Refresh
        </button>
        {overview && (
          <span className="adm-dl-hint">
            Mode <strong>{overview.config.mode}</strong> · rollout {overview.config.rollout_percent}% · tokenizers{' '}
            {Object.entries(overview.tokenizers).map(([name, state]) => `${name} ${state}`).join(', ')}
          </span>
        )}
      </div>
      <p className="adm-dl-hint">
        Estimated figures are tokenizer counts made before sending. Actual figures are the usage the provider reported.
        They are never mixed. Costs use the configured LLM_MODEL_PRICING only; models without a price are shown as unpriced.
      </p>
      {notice && <p className="adm-dl-hint" role="status">{notice}</p>}
      {error && <p className="org-alert" role="alert">{error}</p>}
      {!overview && !error && (
        <div className="adm-skeleton-list" role="status" aria-label="Loading token optimizer data">
          <span className="adm-skeleton" />
          <span className="adm-skeleton" />
        </div>
      )}

      {overview && s && (
        <>
          <section aria-labelledby="tok-overall">
            <h4 id="tok-overall">Overall ({overview.window_days === 1 ? 'last 24 hours' : `last ${overview.window_days} days`})</h4>
            {s.requests === 0 ? (
              <p className="adm-dl-hint">No optimized requests in this window yet.</p>
            ) : (
              <div className="org-table-wrap">
                <table className="org-table" aria-label="Overall token optimization">
                  <tbody>
                    <tr><th scope="row">Requests</th><td>{tokens(s.requests)} ({tokens(s.applied)} optimized, {tokens(s.shadow)} shadow{Object.entries(s.not_applied).filter(([r]) => r !== 'shadow').map(([r, n]) => `, ${n} ${REASON_LABELS[r] ?? r}`).join('')})</td></tr>
                    <tr><th scope="row">Estimated input before → after</th><td data-testid="before-after">{tokens(s.estimated_original_tokens)} → {tokens(s.estimated_sent_tokens)} tokens</td></tr>
                    <tr><th scope="row">Estimated tokens saved (optimized requests)</th><td>{tokens(s.estimated_saved_tokens)}{s.estimated_reduction_percent !== null && ` (${s.estimated_reduction_percent}% of their original input)`}</td></tr>
                    {s.shadow > 0 && <tr><th scope="row">Saveable in shadow requests (not applied)</th><td>{tokens(s.shadow_estimated_saveable_tokens)}</td></tr>}
                    <tr><th scope="row">Actual provider usage</th><td>{tokens(s.actual_input_tokens)} input · {tokens(s.actual_output_tokens)} output · {tokens(s.actual_cached_tokens)} cached input ({tokens(s.calls_with_actual_usage)} calls reported usage, {tokens(s.calls_estimated_only)} estimated only)</td></tr>
                    <tr><th scope="row">Estimate accuracy</th><td>{ratioText(s.estimate_vs_actual)}</td></tr>
                    <tr><th scope="row">Retries / fallbacks</th><td>{tokens(s.provider_calls)} provider calls, {tokens(s.failed_calls)} failed, {tokens(s.retries)} retries, {tokens(s.fallback_requests)} requests answered after a fallback</td></tr>
                    <tr><th scope="row">Cost</th><td>actual {usd(s.actual_cost_usd)}{s.unpriced_calls ? ` (+${s.unpriced_calls} unpriced calls)` : ''} · estimated saved {usd(s.estimated_cost_saved_usd)}{s.unpriced_saving_requests ? ` (+${s.unpriced_saving_requests} unpriced requests)` : ''}</td></tr>
                    <tr><th scope="row">Complexity</th><td>{Object.entries(s.complexity).map(([k, v]) => `${k} ${v}`).join(' · ')}</td></tr>
                    <tr><th scope="row">Budget checks</th><td>{tokens(s.budget_violations)} over budget · {tokens(s.mandatory_overflow_requests)} with fixed instructions above their allocation · optimizer {s.optimizer_ms_avg ?? '—'} ms average</td></tr>
                    <tr><th scope="row">Token counting</th><td>{Object.entries(s.token_methods).map(([k, v]) => `${k} ${v}`).join(' · ')}</td></tr>
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section aria-labelledby="tok-components">
            <h4 id="tok-components">By component (estimated tokens)</h4>
            <div className="org-table-wrap">
              <table className="org-table" aria-label="Savings by component">
                <thead>
                  <tr>
                    <th scope="col">Component</th>
                    <th scope="col" className="num">Before</th>
                    <th scope="col" className="num">After</th>
                    <th scope="col" className="num">Saved</th>
                    <th scope="col" className="num">Allocated</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(overview.components.sections).map(([name, v]) => (
                    <tr key={name} data-section={name}>
                      <td>{SECTION_LABELS[name] ?? name}</td>
                      <td className="num">{tokens(v.original)}</td>
                      <td className="num">{tokens(v.optimized)}</td>
                      <td className="num">{tokens(v.saved)} <small>{percent(v.saved, v.original)}</small></td>
                      <td className="num">{v.allocated ? tokens(v.allocated) : '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="adm-dl-hint">
              Duplicates removed: {tokens(overview.components.stats['rag.duplicates_removed'] ?? 0)} chunks,{' '}
              {tokens(overview.components.stats['history.duplicates_removed'] ?? 0)} messages · chunks compressed{' '}
              {tokens(overview.components.stats['rag.compressed'] ?? 0)} (rejected by validation{' '}
              {tokens(overview.components.stats['rag.compression_rejected'] ?? 0)}) · summary fallbacks{' '}
              {tokens(overview.components.stats['summary.fallback'] ?? 0)}
            </p>
            <p className="adm-dl-hint">
              Cache: summaries {hitRate(overview.components.cache, 'summary')} · retrieved passages{' '}
              {hitRate(overview.components.cache, 'evidence')} · prompt prefix repeats {hitRate(overview.components.cache, 'prefix')}
            </p>
          </section>

          <section aria-labelledby="tok-providers">
            <h4 id="tok-providers">By provider, model and API key</h4>
            {providers.length === 0 ? (
              <p className="adm-dl-hint">No provider calls recorded for optimized requests in this window.</p>
            ) : (
              <div className="org-table-wrap">
                <table className="org-table" aria-label="Usage by provider">
                  <thead>
                    <tr>
                      <th scope="col">Provider / model</th>
                      <th scope="col">Key</th>
                      <th scope="col" className="num">Calls (ok / failed)</th>
                      <th scope="col" className="num">Retries / fallback answers</th>
                      <th scope="col" className="num">Actual input / output / cached</th>
                      <th scope="col" className="num">Est. saved</th>
                      <th scope="col" className="num">Actual cost / est. saved</th>
                    </tr>
                  </thead>
                  <tbody>
                    {providers.map((p) => (
                      <tr key={`${p.provider}:${p.model}:${p.key_label ?? ''}`}>
                        <td><strong>{p.provider}</strong><small>{p.model}</small></td>
                        <td>{p.key_label ?? '—'}</td>
                        <td className="num">{p.calls} ({p.successes} / {p.failures})</td>
                        <td className="num">{p.retries} / {p.fallback_answers}</td>
                        <td className="num">
                          {tokens(p.actual_input_tokens)} / {tokens(p.actual_output_tokens)} / {tokens(p.actual_cached_tokens)}
                          {p.estimated_only_calls > 0 && <small>{p.estimated_only_calls} calls without provider usage</small>}
                        </td>
                        <td className="num">{tokens(p.estimated_saved_tokens)}</td>
                        <td className="num">{usd(p.actual_cost_usd)} / {usd(p.estimated_cost_saved_usd)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section aria-labelledby="tok-users">
            <h4 id="tok-users">By user</h4>
            {users.length === 0 ? (
              <p className="adm-dl-hint">No user requests in this window.</p>
            ) : (
              <div className="org-table-wrap">
                <table className="org-table" aria-label="Usage by user">
                  <thead>
                    <tr>
                      <th scope="col">User</th>
                      <th scope="col" className="num">Requests (optimized)</th>
                      <th scope="col" className="num">Conversations</th>
                      <th scope="col" className="num">Est. before → after</th>
                      <th scope="col" className="num">Est. saved</th>
                      <th scope="col" className="num">Actual input / output</th>
                    </tr>
                  </thead>
                  <tbody>
                    {users.map((u) => (
                      <tr key={u.user_id ?? 'system'}>
                        <td>{u.email ?? (u.user_id ? u.user_id : 'system / background')}</td>
                        <td className="num">{u.requests} ({u.applied})</td>
                        <td className="num">{u.conversations}</td>
                        <td className="num">{tokens(u.estimated_original_tokens)} → {tokens(u.estimated_sent_tokens)}</td>
                        <td className="num">{tokens(u.estimated_saved_tokens)}</td>
                        <td className="num">{tokens(u.actual_input_tokens)} / {tokens(u.actual_output_tokens)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section aria-labelledby="tok-requests">
            <h4 id="tok-requests">Latest requests (before / after)</h4>
            {requests.length === 0 ? (
              <p className="adm-dl-hint">No requests yet.</p>
            ) : (
              <div className="org-table-wrap">
                <table className="org-table" aria-label="Latest optimized requests">
                  <thead>
                    <tr>
                      <th scope="col">When</th>
                      <th scope="col">Path / complexity</th>
                      <th scope="col">Status</th>
                      <th scope="col" className="num">Est. before → sent</th>
                      <th scope="col">Provider calls (actual input tokens)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {requests.map((r) => (
                      <tr key={r.id}>
                        <td>{new Date(r.created_at).toLocaleString()}</td>
                        <td>{r.path} · {r.complexity}<small>{r.token_method} count</small></td>
                        <td>{r.applied ? 'optimized' : REASON_LABELS[r.reason ?? 'unknown'] ?? r.reason}{!r.budget_ok && <small>over budget</small>}</td>
                        <td className="num">{tokens(r.estimated_original_tokens)} → {tokens(r.estimated_sent_tokens)} <small>{percent(r.estimated_original_tokens - r.estimated_sent_tokens, r.estimated_original_tokens)} less</small></td>
                        <td>
                          {r.calls.length === 0 ? '—' : r.calls.map((c, i) => (
                            <small key={i}>
                              {c.provider} {c.model} {c.key_label ? `(${c.key_label})` : ''}: {c.status === 'success' ? (c.tokens_estimated ? `${tokens(c.input_tokens)} (estimated, not reported)` : `${tokens(c.input_tokens)}${c.cached_tokens ? `, ${tokens(c.cached_tokens)} cached` : ''}`) : c.failure_category ?? c.status}
                            </small>
                          ))}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}

      {form && (
        <section aria-labelledby="tok-settings">
          <h4 id="tok-settings">Settings</h4>
          <div className="llm-form-grid">
            <label>
              Mode{' '}
              <select value={form.mode} onChange={(e) => set('mode', e.target.value as OptimizerForm['mode'])}>
                <option value="on">On: send the optimized context</option>
                <option value="shadow">Shadow: measure only, send the original</option>
                <option value="off">Off</option>
              </select>
            </label>
            <label>Rollout % (users in the optimized group) <input value={form.rollout_percent} onChange={(e) => set('rollout_percent', e.target.value)} inputMode="numeric" /></label>
            <label>Recent messages kept <input value={form.history_messages} onChange={(e) => set('history_messages', e.target.value)} inputMode="numeric" /></label>
            <label>Minimum chunks <input value={form.rag_min_chunks} onChange={(e) => set('rag_min_chunks', e.target.value)} inputMode="numeric" /></label>
            <label>Maximum chunks <input value={form.rag_max_chunks} onChange={(e) => set('rag_max_chunks', e.target.value)} inputMode="numeric" /></label>
            <label>Tokens per chunk <input value={form.rag_chunk_tokens} onChange={(e) => set('rag_chunk_tokens', e.target.value)} inputMode="numeric" /></label>
            <label>Summary token limit <input value={form.summary_max_tokens} onChange={(e) => set('summary_max_tokens', e.target.value)} inputMode="numeric" /></label>
            <label>Output reserve (tokens) <input value={form.output_reserve_tokens} onChange={(e) => set('output_reserve_tokens', e.target.value)} inputMode="numeric" /></label>
            <label>
              <input type="checkbox" checked={form.strict_total} onChange={(e) => set('strict_total', e.target.checked)} /> Strict total
              (fixed instructions above their allocation reduce the optional context instead of raising the total)
            </label>
          </div>
          <div className="org-table-wrap">
            <table className="org-table" aria-label="Token budgets by complexity">
              <thead>
                <tr>
                  <th scope="col">Profile</th>
                  {BUDGET_FIELDS.map((f) => <th key={f} scope="col" className="num">{f}</th>)}
                </tr>
              </thead>
              <tbody>
                {PROFILE_NAMES.map((name) => (
                  <tr key={name}>
                    <td>{name}</td>
                    {BUDGET_FIELDS.map((f) => (
                      <td key={f} className="num">
                        <input aria-label={`${name} ${f}`} value={form.profiles[name][f]} onChange={(e) => setBudget(name, f, e.target.value)} inputMode="numeric" size={6} />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <button type="button" className="adm-btn adm-btn-primary" onClick={() => void save()} disabled={busy}>
            <Save aria-hidden="true" /> Save settings
          </button>
        </section>
      )}
    </div>
  );
}
