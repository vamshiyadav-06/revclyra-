import { useEffect, useRef, type KeyboardEvent } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { ChevronUp, LogOut, Settings, UserRound } from 'lucide-react';
import { useAuth } from '../../../context/AuthContext';
import { usePopover } from './usePopover';
import { initialsFor } from './initials';
import { ADMIN_ACCOUNT_LINKS } from './adminNav';

interface AdminProfileMenuProps {
  accountLinks?: { profile: string; settings: string };
  signOutPath?: string;
  fallbackName?: string;
  avatar?: string;
}

/**
 * Account row at the bottom of the sidebar, like the chat workspace: avatar, name and email.
 * Opens upward with the same options as the chat profile menu: Your Profile, Settings & Theme
 * (the shared /app pages) and Sign out (same logout and redirect as before).
 */
export function AdminProfileMenu({
  accountLinks = ADMIN_ACCOUNT_LINKS,
  signOutPath = '/admin/login',
  fallbackName = 'Super Admin',
  avatar,
}: AdminProfileMenuProps) {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const { open, toggle, close, rootRef, buttonRef } = usePopover();
  const menuRef = useRef<HTMLDivElement>(null);

  const displayName = user?.name || fallbackName;
  const initials = initialsFor(user?.name || user?.email || fallbackName);

  useEffect(() => {
    if (open) menuRef.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
  }, [open]);

  const onMenuKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp' && event.key !== 'Home' && event.key !== 'End') return;
    const items = Array.from(menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []);
    if (items.length === 0) return;
    event.preventDefault();
    const index = items.indexOf(document.activeElement as HTMLElement);
    const next =
      event.key === 'Home' ? 0
      : event.key === 'End' ? items.length - 1
      : event.key === 'ArrowDown' ? (index + 1) % items.length
      : (index - 1 + items.length) % items.length;
    items[next].focus();
  };

  const signOut = () => {
    close();
    logout();
    navigate(signOutPath, { replace: true });
  };

  return (
    <div className="adm-popover-root" ref={rootRef}>
      <button
        ref={buttonRef}
        type="button"
        className="adm-profile-btn"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls="adm-profile-menu"
        aria-label={`Account menu for ${displayName}`}
        onClick={toggle}
      >
        <span className="adm-avatar" aria-hidden="true">
          {avatar ? <img src={avatar} alt="" /> : initials}
        </span>
        <span className="adm-profile-text" aria-hidden="true">
          <strong>{displayName}</strong>
          <small>{user?.email || fallbackName}</small>
        </span>
        <ChevronUp size={14} strokeWidth={2.2} aria-hidden="true" className="adm-profile-chevron" />
        <span className="adm-tip" aria-hidden="true">
          {displayName}
        </span>
      </button>

      {open && (
        <div
          id="adm-profile-menu"
          ref={menuRef}
          className="adm-popover adm-menu adm-profile-menu"
          role="menu"
          aria-label="Account"
          onKeyDown={onMenuKeyDown}
        >
          <Link to={accountLinks.profile} role="menuitem" tabIndex={-1} className="adm-menu-item" onClick={() => close(false)}>
            <UserRound size={15} strokeWidth={2} aria-hidden="true" />
            <span>Your Profile</span>
          </Link>
          <Link to={accountLinks.settings} role="menuitem" tabIndex={-1} className="adm-menu-item" onClick={() => close(false)}>
            <Settings size={15} strokeWidth={2} aria-hidden="true" />
            <span>Settings &amp; Theme</span>
          </Link>
          <div className="adm-menu-divider" role="separator" />
          <button type="button" role="menuitem" tabIndex={-1} className="adm-menu-item adm-menu-danger" onClick={signOut}>
            <LogOut size={15} strokeWidth={2} aria-hidden="true" />
            <span>Sign out</span>
          </button>
        </div>
      )}
    </div>
  );
}
