import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { Bell, CheckCircle2, ChevronRight, RefreshCw } from 'lucide-react';
import { apiAdminListLoginLockouts, apiAdminListOrganisations } from '../../../services/api';
import { buildAttentionItems, countOrganisations } from '../../../pages/admin/adminStats';
import { onAdminDataChanged } from './adminEvents';
import { usePopover } from './usePopover';

interface NotificationSummary {
  loaded: boolean;
  requested: number | null;
  locked: number | null;
  failed: boolean;
}

/**
 * Header bell. Lists only things an administrator can act on, computed from existing endpoints:
 * organisation requests awaiting approval and locked accounts. No invented messages.
 */
export function AdminNotifications() {
  const { pathname } = useLocation();
  const { open, toggle, close, rootRef, buttonRef } = usePopover();
  const [summary, setSummary] = useState<NotificationSummary>({ loaded: false, requested: null, locked: null, failed: false });
  const mounted = useRef(true);

  const load = useCallback(async () => {
    const [orgs, locks] = await Promise.allSettled([apiAdminListOrganisations(), apiAdminListLoginLockouts()]);
    if (!mounted.current) return;
    setSummary({
      loaded: true,
      requested: orgs.status === 'fulfilled' ? countOrganisations(orgs.value).requested : null,
      locked: locks.status === 'fulfilled' ? locks.value.users.length : null,
      failed: orgs.status === 'rejected' || locks.status === 'rejected',
    });
  }, []);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  // Fresh counts on every admin page, after account changes, and when the browser tab regains focus.
  useEffect(() => {
    void load();
  }, [load, pathname]);

  useEffect(() => {
    const unsubscribe = onAdminDataChanged(() => void load());
    const onFocus = () => void load();
    window.addEventListener('focus', onFocus);
    return () => {
      unsubscribe();
      window.removeEventListener('focus', onFocus);
    };
  }, [load]);

  const items = buildAttentionItems({ requestedOrganisations: summary.requested, lockedAccounts: summary.locked });
  const total = items.reduce((sum, item) => sum + item.count, 0);

  return (
    <div className="adm-popover-root" ref={rootRef}>
      <button
        ref={buttonRef}
        type="button"
        className="adm-round-btn"
        aria-label={total > 0 ? `Notifications, ${total} need attention` : 'Notifications'}
        aria-haspopup="true"
        aria-expanded={open}
        aria-controls="adm-notifications"
        onClick={toggle}
      >
        <Bell size={20} strokeWidth={2} aria-hidden="true" />
        {total > 0 && (
          <span className="adm-badge" aria-hidden="true">
            {total > 9 ? '9+' : total}
          </span>
        )}
      </button>

      {open && (
        <div id="adm-notifications" className="adm-popover adm-popover-wide" role="region" aria-label="Notifications">
          <div className="adm-popover-head">
            <strong>Notifications</strong>
            <button type="button" className="adm-link-btn" onClick={() => void load()}>
              <RefreshCw size={13} aria-hidden="true" /> Refresh
            </button>
          </div>

          {!summary.loaded ? (
            <p className="adm-popover-note" role="status">
              Loading notifications…
            </p>
          ) : (
            <>
              {items.length > 0 && (
                <ul className="adm-notice-list">
                  {items.map((item) => (
                    <li key={item.id}>
                      <Link to={item.to} className="adm-notice-item" onClick={() => close()}>
                        <span className={`adm-dot adm-dot-${item.tone}`} aria-hidden="true" />
                        <span className="adm-notice-text">{item.text}</span>
                        <ChevronRight size={16} aria-hidden="true" />
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
              {items.length === 0 && !summary.failed && (
                <div className="adm-popover-empty">
                  <CheckCircle2 size={22} aria-hidden="true" />
                  <strong>You&rsquo;re all caught up</strong>
                  <span>No organisation requests or locked accounts need attention.</span>
                </div>
              )}
              {summary.failed && (
                <p className="adm-popover-note adm-popover-error" role="alert">
                  Some notifications could not be loaded.{' '}
                  <button type="button" className="adm-link-btn" onClick={() => void load()}>
                    Try again
                  </button>
                </p>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
