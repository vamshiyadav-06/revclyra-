import React, { useCallback, useEffect, useState } from 'react';
import { UserPlus } from 'lucide-react';
import { apiAdminGetSecurityControls, apiAdminSetRegistration } from '../../services/api';

export const NewUserSignInToggle: React.FC = () => {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // State is only set when the request settles, never synchronously inside the effect that loads it.
  const load = useCallback(() => apiAdminGetSecurityControls().then(
    (controls) => {
      setEnabled(controls.registration_enabled);
      setError(null);
    },
    (err: unknown) => setError(err instanceof Error ? err.message : 'Could not load sign-up status.'),
  ), []);

  useEffect(() => { void load(); }, [load]);

  const toggle = async () => {
    if (enabled === null || busy) return;
    setBusy(true);
    setError(null);
    try {
      const result = await apiAdminSetRegistration(!enabled);
      setEnabled(result.registration_enabled);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not update sign-up availability.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="adm-signup">
      {/* A switch: the label names the setting, aria-checked carries its state (server-backed). */}
      <button
        type="button"
        role="switch"
        aria-checked={enabled === true}
        onClick={() => void toggle()}
        disabled={enabled === null || busy}
        aria-label="Enable new user sign-in"
        title={error || (enabled ? 'New users can create accounts. Click to turn this off.' : 'Allow new users to create accounts and sign in')}
        className="adm-pill-btn adm-pill-accent"
      >
        <UserPlus size={15} strokeWidth={2} aria-hidden="true" className="adm-pill-icon" />
        <span className="adm-pill-label">{enabled === null ? 'Loading sign-up…' : 'New user sign-in'}</span>
        {enabled !== null && (
          <span className={`adm-switch${enabled ? ' is-on' : ''}`} aria-hidden="true">
            <span className="adm-switch-text">{enabled ? 'ON' : 'OFF'}</span>
            <span className="adm-switch-knob" />
          </span>
        )}
      </button>
      {/* Overlaid so an error never changes the header height or shifts neighbouring buttons. */}
      {error && (
        <span role="alert" className="adm-signup-error">
          {error}
        </span>
      )}
    </div>
  );
};
