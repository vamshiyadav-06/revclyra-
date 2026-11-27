import { Menu } from 'lucide-react';
import { NewUserSignInToggle } from '../NewUserSignInToggle';
import { AdminNotifications } from './AdminNotifications';

interface AdminHeaderProps {
  menuOpen: boolean;
  onMenu: () => void;
}

/** Top bar, styled like the chat workspace top bar: title on the left, small controls on the right. */
export function AdminHeader({ menuOpen, onMenu }: AdminHeaderProps) {
  return (
    <header className="adm-header">
      <button
        type="button"
        className="adm-icon-btn adm-menu-btn"
        aria-label="Open navigation"
        aria-controls="adm-sidebar"
        aria-expanded={menuOpen}
        onClick={onMenu}
      >
        <Menu size={18} aria-hidden="true" />
      </button>

      <div className="adm-header-title">
        <h1>Super Admin</h1>
        <span className="adm-header-tag">Console</span>
      </div>

      <div className="adm-header-actions">
        <NewUserSignInToggle />
        <AdminNotifications />
      </div>
    </header>
  );
}
