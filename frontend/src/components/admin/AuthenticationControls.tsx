import React, { useCallback, useEffect, useState } from 'react';
import { KeyRound, RefreshCw, ShieldCheck } from 'lucide-react';
import {
  apiAdminGetSecurityControls,
  apiAdminIssueLoginUnlockKey,
  apiAdminListLoginLockouts,
} from '../../services/api';
import type { AdminSecurityControls, LoginLockout } from '../../services/api';
import { useRefreshSpinner } from '../ui/useRefreshSpinner';
import { formatDateTime } from '../organisation/orgFormat';
import { AdminCardHeader } from './shell/AdminCardHeader';
import { notifyAdminDataChanged } from './shell/adminEvents';
import { asUtcTimestamp } from './shell/adminTime';
import '../organisation/organisation.css';

/** Super Admin: Login lockouts. Lists locked accounts and issues one-time unlock keys (shown once). */
export const AuthenticationControls: React.FC = () => {
  const [controls, setControls] = useState<AdminSecurityControls | null>(null);
  const [lockouts, setLockouts] = useState<LoginLockout[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [issued, setIssued] = useState<{ email: string; key: string; expires_at: string } | null>(null);
  const spinner = useRefreshSpinner();

  // State is only set when the requests settle, never synchronously inside the effect that loads it.
  const refresh = useCallback(() => Promise.all([apiAdminGetSecurityControls(), apiAdminListLoginLockouts()])
    .then(
      ([nextControls, nextLockouts]) => {
        setError(null);
        setControls(nextControls);
        setLockouts(nextLockouts.users);
      },
      (err: unknown) => setError(err instanceof Error ? err.message : 'Could not load authentication controls.'),
    )
    .finally(() => setLoaded(true)), []);

  useEffect(() => { void refresh(); }, [refresh]);

  const issueKey = async (account: LoginLockout) => {
    setBusy(account.id);
    setError(null);
    setIssued(null);
    try {
      const result = await apiAdminIssueLoginUnlockKey(account.id);
      setIssued({ email: result.email, key: result.key, expires_at: result.expires_at });
      await refresh();
      notifyAdminDataChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not issue an unlock key.');
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="org-console org-panel adm-card" aria-labelledby="auth-controls-heading">
      <AdminCardHeader
        title="Login lockouts"
        titleId="auth-controls-heading"
        description={`After ${controls?.login_max_failures ?? 5} failed passwords a user account is locked. Super admin accounts are exempt. Issue a one-use key, valid for ${controls?.unlock_key_ttl_minutes ?? 15} minutes, so the user can sign in again.`}
        actions={
          <button
            type="button"
            onClick={() => { spinner.start(); void refresh().finally(spinner.stop); }}
            disabled={spinner.spinning}
            aria-busy={spinner.spinning}
            className="adm-btn"
            aria-label="Refresh authentication controls"
          >
            <RefreshCw size={16} aria-hidden="true" className={spinner.spinning ? 'animate-spin' : ''} /> Refresh
          </button>
        }
      />

      {error && (
        <p role="alert" className="org-alert">
          {error}
        </p>
      )}

      {issued && (
        <div className="adm-secret" role="status">
          <h3>One-time key for {issued.email}</h3>
          <p>
            Give this key to the user through your approved private channel. It will not be shown again and expires at{' '}
            {new Date(issued.expires_at).toLocaleString()}.
          </p>
          <code>{issued.key}</code>
        </div>
      )}

      <div className="adm-section-row">
        <h3 className="adm-subsection-title">Locked accounts</h3>
        <span className="adm-count-pill" aria-label={`${lockouts.length} locked accounts`}>
          {lockouts.length}
        </span>
      </div>

      {!loaded ? (
        <div className="adm-skeleton-list" role="status" aria-label="Loading locked accounts">
          <span className="adm-skeleton" />
          <span className="adm-skeleton" />
        </div>
      ) : lockouts.length === 0 ? (
        <div className="adm-state">
          <span className="adm-state-icon adm-state-icon-success" aria-hidden="true">
            <ShieldCheck size={22} />
          </span>
          <strong>No accounts are currently locked.</strong>
          <span>Accounts appear here after repeated failed sign-in attempts.</span>
        </div>
      ) : (
        <div className="org-table-wrap">
          <table className="org-table">
            <thead>
              <tr>
                <th scope="col">Account</th>
                <th scope="col">Type</th>
                <th scope="col">Locked since</th>
                <th scope="col">Unlock key</th>
                <th scope="col">
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {lockouts.map((account) => (
                <tr key={account.id}>
                  <td>
                    <strong>{account.name}</strong>
                    <small>{account.email}</small>
                  </td>
                  <td className="adm-capitalise">{account.account_type}</td>
                  <td>{formatDateTime(asUtcTimestamp(account.locked_at))}</td>
                  <td>
                    {account.key_expires_at ? (
                      <span className="org-badge org-badge-warn">
                        Issued · expires {formatDateTime(asUtcTimestamp(account.key_expires_at))}
                      </span>
                    ) : (
                      <small>Not issued</small>
                    )}
                  </td>
                  <td>
                    <div className="org-row-actions">
                      <button
                        type="button"
                        disabled={busy !== null}
                        onClick={() => void issueKey(account)}
                        className="adm-btn adm-btn-primary adm-btn-sm"
                      >
                        <KeyRound size={15} aria-hidden="true" /> {busy === account.id ? 'Issuing…' : 'Issue one-time key'}
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
};
