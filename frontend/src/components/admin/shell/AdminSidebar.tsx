import { useEffect, useRef } from 'react';
import { NavLink, useLocation } from 'react-router-dom';
import { ChevronDown, Settings } from 'lucide-react';
import { AdminBrand } from './AdminBrand';
import { ADMIN_ACCOUNT_LINKS, ADMIN_HOME, ADMIN_NAV_GROUPS, PAGES_WITH_SUBPAGES, groupForPath, type AdminNavItem } from './adminNav';
import { usePersistentState } from './usePersistentState';
import { AdminProfileMenu } from './AdminProfileMenu';

interface AdminSidebarProps {
  compact: boolean;
  onToggleCompact: () => void;
  mobileOpen: boolean;
  onClose: () => void;
}

const COLLAPSED_KEY = 'clyptus-admin-nav-collapsed';

function NavItemLink({ item, onNavigate }: { item: AdminNavItem; onNavigate: () => void }) {
  const Icon = item.icon;
  return (
    <NavLink to={item.to} end={!PAGES_WITH_SUBPAGES.has(item.id)} className="adm-nav-link" onClick={onNavigate}>
      <Icon size={16} strokeWidth={2} aria-hidden="true" className="adm-nav-icon" />
      <span className="adm-nav-label">{item.label}</span>
      <span className="adm-tip" aria-hidden="true">
        {item.label}
      </span>
    </NavLink>
  );
}

/**
 * Super Admin sidebar, styled like the chat workspace sidebar. Real pages only, independently
 * collapsible categories, exactly one highlighted page.
 */
export function AdminSidebar({ compact, onToggleCompact, mobileOpen, onClose }: AdminSidebarProps) {
  const { pathname } = useLocation();
  const activeGroup = groupForPath(pathname);
  const closeRef = useRef<HTMLButtonElement>(null);

  // Each category remembers its own open/closed state; the one holding the current page always starts open.
  const [collapsed, setCollapsed] = usePersistentState<Record<string, boolean>>(COLLAPSED_KEY, {}, (stored) =>
    activeGroup && stored[activeGroup] ? { ...stored, [activeGroup]: false } : stored,
  );

  useEffect(() => {
    if (activeGroup) setCollapsed((current) => (current[activeGroup] ? { ...current, [activeGroup]: false } : current));
  }, [activeGroup, setCollapsed]);

  useEffect(() => {
    if (mobileOpen) closeRef.current?.focus();
  }, [mobileOpen]);

  const toggleGroup = (id: string) => setCollapsed((current) => ({ ...current, [id]: !current[id] }));

  return (
    <aside id="adm-sidebar" className={`adm-sidebar${mobileOpen ? ' is-open' : ''}`} aria-label="Super Admin">
      <AdminBrand
        home={ADMIN_HOME.to}
        homeLabel="Clyptus Super Admin home"
        compact={compact}
        onToggleCompact={onToggleCompact}
        onClose={onClose}
        closeRef={closeRef}
        compactTooltip
      />

      <nav className="adm-nav" aria-label="Super Admin sections">
        <NavItemLink item={ADMIN_HOME} onNavigate={onClose} />

        {ADMIN_NAV_GROUPS.map((group) => {
          const isCollapsed = Boolean(collapsed[group.id]);
          const panelId = `adm-nav-${group.id}`;
          return (
            <div key={group.id} className="adm-nav-group">
              <button
                type="button"
                className="adm-nav-group-btn"
                aria-expanded={!isCollapsed}
                aria-controls={panelId}
                onClick={() => toggleGroup(group.id)}
              >
                <span className="adm-nav-group-label">{group.label}</span>
                <ChevronDown size={14} aria-hidden="true" className="adm-nav-chevron" />
              </button>
              <div id={panelId} className={`adm-nav-panel${isCollapsed ? ' is-collapsed' : ''}`}>
                <ul className="adm-nav-list">
                  {group.items.map((item) => (
                    <li key={item.id}>
                      <NavItemLink item={item} onNavigate={onClose} />
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          );
        })}
      </nav>

      <div className="adm-sidebar-footer">
        {/* Same as the chat sidebar: a Settings row above the account card. It opens the shared Settings page
            inside the admin portal (/admin/settings), not the chat workspace. */}
        <NavLink to={ADMIN_ACCOUNT_LINKS.settings} end className="adm-nav-link" title="Account and Workspace Settings" onClick={onClose}>
          <Settings size={16} strokeWidth={2} aria-hidden="true" className="adm-nav-icon" />
          <span className="adm-nav-label">Settings</span>
          <span className="adm-tip" aria-hidden="true">
            Settings
          </span>
        </NavLink>
        <AdminProfileMenu />
      </div>
    </aside>
  );
}
