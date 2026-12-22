import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { Bell, CheckCircle2, ChevronRight, RefreshCw, X } from 'lucide-react';
import {
  apiAdminListLoginLockouts,
  apiAdminListOrganisations,
  apiListNotifications,
  apiNotificationAction,
  type AppNotification,
} from '../../../services/api';
import { KnowledgeUpdatePopup } from '../knowledge/KnowledgeUpdatePopup';
import { buildAttentionItems, countOrganisations } from '../../../pages/admin/adminStats';
import { onAdminDataChanged } from './adminEvents';
import { usePopover } from './usePopover';

interface NotificationSummary {
  loaded: boolean;
  requested: number | null;
  locked: number | null;
  failed: boolean;
  /** Persisted notifications (knowledge updates); the same list on every device of this administrator. */
  saved: AppNotification[];
}

/** Persisted notifications are polled while the admin console is open (and on focus or navigation). */
const POLL_MS = 60_000;

/**
 * Header bell. Lists only things an administrator can act on, computed from existing endpoints:
 * organisation requests awaiting approval, locked accounts, and persisted knowledge-update notifications.
 * A new approval request opens the knowledge update popup once. No invented messages.
 */
export function AdminNotifications() {
  const { pathname } = useLocation();
  const { open, toggle, close, rootRef, buttonRef } = usePopover();
  const [summary, setSummary] = useState<NotificationSummary>({ loaded: false, requested: null, locked: null, failed: false, saved: [] });
  const [popupClosed, setPopupClosed] = useState<string | null>(null);
  const mounted = useRef(true);

  const load = useCallback(async () => {
    const [orgs, locks, saved] = await Promise.allSettled([
      apiAdminListOrganisations(),
      apiAdminListLoginLockouts(),
      apiListNotifications(),
    ]);
    if (!mounted.current) return;
    setSummary({
      loaded: true,
      requested: orgs.status === 'fulfilled' ? countOrganisations(orgs.value).requested : null,
      locked: locks.status === 'fulfilled' ? locks.value.users.length : null,
      failed: orgs.status === 'rejected' || locks.status === 'rejected' || saved.status === 'rejected',
      saved: saved.status === 'fulfilled' ? saved.value.items : [],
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
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => {
      unsubscribe();
      window.removeEventListener('focus', onFocus);
      window.clearInterval(timer);
    };
  }, [load]);

  const act = (id: string, action: 'read' | 'dismiss') => {
    void apiNotificationAction(id, action).catch(() => undefined).finally(() => void load());
  };

  const items = buildAttentionItems({ requestedOrganisations: summary.requested, lockedAccounts: summary.locked });
  const unreadSaved = summary.saved.filter((note) => !note.read).length;
  const total = items.reduce((sum, item) => sum + item.count, 0) + unreadSaved;
  // One popup at a time: the newest approval request that is unread, not snoozed and still undecided.
  const popup = summary.saved.find(
    (note) => note.kind === 'update_pending' && note.actionable && !note.read && !note.snoozed && note.id !== popupClosed,
  );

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
              {summary.saved.length > 0 && (
                <ul className="adm-notice-list" aria-label="Knowledge updates">
                  {summary.saved.slice(0, 8).map((note) => (
                    <li key={note.id} className="adm-notice-row">
                      <Link
                        to={note.update_id ? `/admin/knowledge?update=${encodeURIComponent(note.update_id)}` : '/admin/knowledge'}
                        className="adm-notice-item"
                        onClick={() => {
                          if (!note.read) act(note.id, 'read');
                          close();
                        }}
                      >
                        <span className={`adm-dot adm-dot-${note.actionable ? 'warn' : note.read ? 'neutral' : 'brand'}`} aria-hidden="true" />
                        <span className="adm-notice-text">
                          <strong>{note.title}</strong>
                          <span className="adm-notice-sub">{note.body}</span>
                        </span>
                        <ChevronRight size={16} aria-hidden="true" />
                      </Link>
                      <button type="button" className="adm-icon-btn adm-icon-btn-sm" aria-label={`Dismiss: ${note.title}`}
                        onClick={() => act(note.id, 'dismiss')}>
                        <X size={14} aria-hidden="true" />
                      </button>
                    </li>
                  ))}
                </ul>
              )}
              {items.length === 0 && summary.saved.length === 0 && !summary.failed && (
                <div className="adm-popover-empty">
                  <CheckCircle2 size={22} aria-hidden="true" />
                  <strong>You&rsquo;re all caught up</strong>
                  <span>No organisation requests, locked accounts or knowledge updates need attention.</span>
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
      {popup && (
        <KnowledgeUpdatePopup
          key={popup.id}
          notification={popup}
          onDone={() => {
            setPopupClosed(popup.id);
            void load();
          }}
        />
      )}
    </div>
  );
}
