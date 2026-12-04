export function AuthenticatorField({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  return <div className="auth-field">
    <label htmlFor="auth-factor">Authenticator or recovery code</label>
    <div className="auth-input"><input id="auth-factor" autoComplete="one-time-code" required
      maxLength={64} value={value} onChange={event => onChange(event.target.value)} /></div>
    <small className="auth-hint">Use your authenticator app or an unused recovery code.</small>
  </div>;
}
