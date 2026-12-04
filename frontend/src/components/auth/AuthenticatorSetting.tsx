import { useEffect, useRef, useState, type FormEvent } from 'react';
import { ShieldCheck } from 'lucide-react';
import { useAuth } from '../../context/AuthContext';
import { apiMfaBegin, apiMfaConfirm, apiMfaDisable, apiMfaStatus, type MfaStatus } from '../../services/api';
import { SettingsSection } from '../ui/SettingsSection';

export function AuthenticatorSetting() {
  const { applySession } = useAuth();
  const [state, setState] = useState<MfaStatus | null>(null);
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const [secret, setSecret] = useState('');
  const [recovery, setRecovery] = useState<string[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  useEffect(() => {
    let active = true;
    apiMfaStatus().then(value => { if (active) setState(value); })
      .catch(() => { if (active) setError('Could not load authenticator settings.'); });
    return () => { active = false; };
  }, []);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (inFlight.current || !state) return;
    inFlight.current = true;
    setBusy(true); setError('');
    try {
      if (state.enabled) {
        const result = await apiMfaDisable(password, code.trim());
        applySession(result.session);
        setState({ ...state, enabled: false, recovery_codes_remaining: 0 });
        setPassword(''); setCode('');
      } else if (secret) {
        const result = await apiMfaConfirm(password, code.trim());
        applySession(result.session);
        setRecovery(result.recovery_codes);
        setState({ ...state, enabled: true, recovery_codes_remaining: result.recovery_codes.length });
        setSecret(''); setPassword(''); setCode('');
      } else {
        const result = await apiMfaBegin(password);
        setSecret(result.secret);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not update authenticator settings.');
    } finally { inFlight.current = false; setBusy(false); }
  };
  return <SettingsSection title="Authenticator security" description="Add a second factor to your sign-in." icon={ShieldCheck}>
    {error && <p role="alert">{error}</p>}
    {!state ? <p>Loading authenticator settings…</p> : <>
      <p>{state.enabled ? `Enabled. ${state.recovery_codes_remaining} recovery codes remaining.` : 'Not enabled.'}</p>
      {recovery.length > 0 ? <div role="status">
        <p>Save these recovery codes securely. Each code works once; they will not be shown again.</p>
        <ul>{recovery.map(value => <li key={value}><code>{value}</code></li>)}</ul>
        <button type="button" className="settings-button" onClick={() => setRecovery([])}>I saved my recovery codes</button>
      </div> : state.enrollment_available || state.enabled ? <form onSubmit={submit} aria-busy={busy} className="auth-form">
        <label htmlFor="mfa-password">Current password</label>
        <input id="mfa-password" type="password" autoComplete="current-password" required maxLength={200}
          value={password} onChange={event => setPassword(event.target.value)} />
        {secret && <div><p>In your authenticator app, add a time-based account named RevClyra using this setup key. Confirm within 10 minutes.</p><code>{secret}</code></div>}
        {(secret || state.enabled) && <>
          <label htmlFor="mfa-code">{state.enabled ? 'Authenticator or recovery code' : 'Authenticator code'}</label>
          <input id="mfa-code" autoComplete="one-time-code" required maxLength={64}
            value={code} onChange={event => setCode(event.target.value)} />
        </>}
        <button className="settings-button" disabled={busy} type="submit">
          {state.enabled ? 'Disable authenticator' : secret ? 'Confirm authenticator' : 'Set up authenticator'}
        </button>
        {secret && <button type="button" className="settings-button" disabled={busy} onClick={() => { setSecret(''); setPassword(''); setCode(''); }}>Cancel setup</button>}
      </form> : <p>Contact your administrator to make authenticator enrollment available.</p>}
    </>}
  </SettingsSection>;
}
