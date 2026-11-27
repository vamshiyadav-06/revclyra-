import { useEffect, useRef, useState } from 'react';
import { Link, NavLink, Outlet, useLocation, useMatch } from 'react-router-dom';
import { Activity, BookOpen, BrainCircuit, ChevronDown, LayoutDashboard, Menu, MessageSquare, PanelLeftClose, PanelLeftOpen, Settings2, Users, X, type LucideIcon } from 'lucide-react';
import logoDarkText from '../../assets/clyptusap-logo-darktext.png';
import logoWhiteText from '../../assets/clyptusap-logo.png';
import iconOnly from '../../assets/clyptusap-icon.png';
import { AdminProfileMenu } from '../../components/admin/shell/AdminProfileMenu';
import { usePersistentState } from '../../components/admin/shell/usePersistentState';
import type { KnowledgeTopicSidebar } from '../../components/organisation/KnowledgeHubView';
import { useAuth } from '../../context/AuthContext';
import { useAppearance } from '../../hooks/useAppearance';
import { ORG_ADMIN_PATH, ORG_HUB_PATH, signOutPathFor } from '../../layouts/accountRouting';
import '../../components/organisation/organisation.css';
import '../../components/admin/shell/admin-shell.css';
import './org-console.css';

const accountLinks = { profile: '/app/profile', settings: '/app/settings' };
const dashboardLinks = [
  { to: ORG_ADMIN_PATH, label: 'Members', icon: Users },
  { to: `${ORG_ADMIN_PATH}/activity`, label: 'Activity', icon: Activity },
  { to: `${ORG_ADMIN_PATH}/settings`, label: 'Settings', icon: Settings2 },
];

function ParentNavRow({ label, labelId, icon: Icon, selected, expanded, controls, onSelect, onToggle }: {
  label: string;
  labelId?: string;
  icon: LucideIcon;
  selected: boolean;
  expanded: boolean;
  controls: string;
  onSelect: () => void;
  onToggle: () => void;
}) {
  return (
    <span className="adm-nav-link org-console-parent-row" data-parent-selected={selected ? 'true' : undefined}>
      <button
        id={labelId}
        type="button"
        className="org-console-parent-label"
        aria-pressed={selected}
        aria-expanded={expanded}
        aria-controls={controls}
        onClick={() => {
          onSelect();
          onToggle();
        }}
      >
        <Icon size={16} strokeWidth={2} aria-hidden="true" className="adm-nav-icon" />
        <span className="adm-nav-label">{label}</span>
      </button>
      <button
        type="button"
        className="org-console-parent-toggle"
        aria-label={`${expanded ? 'Collapse' : 'Expand'} ${label}`}
        aria-expanded={expanded}
        aria-controls={controls}
        onClick={onToggle}
      >
        <ChevronDown size={14} aria-hidden="true" className="adm-nav-chevron" />
      </button>
    </span>
  );
}

export function OrgConsoleLayout() {
  const { user } = useAuth();
  const { pathname, key } = useLocation();
  const onKnowledgeHub = Boolean(useMatch(ORG_HUB_PATH));
  const [compact, setCompact] = usePersistentState('clyptus-org-admin-sidebar-compact', false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [topicTarget, setTopicTarget] = useState<HTMLDivElement | null>(null);
  const [knowledgeExpanded, setKnowledgeExpanded] = useState(onKnowledgeHub);
  const [hubCollapsedOn, setHubCollapsedOn] = useState<string | null>(null);
  const hubExpanded = onKnowledgeHub && hubCollapsedOn !== key;
  const [collapsedOn, setCollapsedOn] = useState<string | null>(null);
  const expanded = collapsedOn !== pathname;
  const [selectedParent, setSelectedParent] = useState<'dashboard' | 'knowledge' | null>(null);
  const [topicSelectedOn, setTopicSelectedOn] = useState<string | null>(null);
  const topicSelected = onKnowledgeHub && topicSelectedOn === key;
  const menuRef = useRef<HTMLButtonElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  useAppearance();

  function closeDrawer() {
    setDrawerOpen(false);
    menuRef.current?.focus();
  }

  useEffect(() => {
    if (!drawerOpen) return;
    // Let the browser apply the drawer's visible state before moving focus into it.
    let focusFrame = window.requestAnimationFrame(() => {
      focusFrame = window.requestAnimationFrame(() => closeRef.current?.focus());
    });
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      if (event.target instanceof HTMLElement && event.target.closest('[role="menu"]')) return;
      closeDrawer();
    };
    document.addEventListener('keydown', onKey);
    return () => {
      window.cancelAnimationFrame(focusFrame);
      document.removeEventListener('keydown', onKey);
    };
  }, [drawerOpen]);

  const closeOnNavigate = () => {
    if (drawerOpen) closeDrawer();
  };

  if (topicSelectedOn !== null && !topicSelected) setTopicSelectedOn(null);

  return (
    <div className={`adm-shell org-admin-shell${compact ? ' is-compact' : ''}${drawerOpen ? ' is-nav-open' : ''}`}>
      <a href="#org-console-main" className="adm-skip">Skip to content</a>

      <aside id="org-console-sidebar" className="adm-sidebar" aria-label="Organisation Admin">
        <div className="adm-brand">
          <Link to={ORG_ADMIN_PATH} className="adm-brand-link" aria-label="Clyptus Organisation Admin home" onClick={closeOnNavigate}>
            <img src={logoDarkText} alt="Clyptus" className="adm-brand-full adm-brand-light" />
            <img src={logoWhiteText} alt="Clyptus" className="adm-brand-full adm-brand-dark" />
            <img src={iconOnly} alt="Clyptus" className="adm-brand-icon" />
          </Link>
          <button
            type="button"
            className="adm-icon-btn adm-compact-btn"
            aria-pressed={compact}
            aria-label={compact ? 'Expand sidebar' : 'Collapse sidebar to icons'}
            onClick={() => setCompact((value) => !value)}
          >
            {compact ? <PanelLeftOpen size={18} aria-hidden="true" /> : <PanelLeftClose size={18} aria-hidden="true" />}
          </button>
          <button ref={closeRef} type="button" className="adm-icon-btn adm-sidebar-close" aria-label="Close navigation" onClick={closeDrawer}>
            <X size={18} aria-hidden="true" />
          </button>
        </div>

        <nav className="adm-nav" aria-label="Organisation Admin sections">
          <div className="adm-nav-group" role="group" aria-labelledby="org-management-label">
            <h2 id="org-management-label" className="org-console-nav-heading">Organisation management</h2>
            <ParentNavRow
              label="Admin Dashboard"
              icon={LayoutDashboard}
              selected={selectedParent === 'dashboard'}
              expanded={expanded}
              controls="org-dashboard-links"
              onSelect={() => setSelectedParent((value) => value === 'dashboard' ? null : 'dashboard')}
              onToggle={() => setCollapsedOn(expanded ? pathname : null)}
            />
            <div id="org-dashboard-links" className={`adm-nav-panel org-console-subnav${expanded ? '' : ' is-collapsed'}`}>
              <ul className="adm-nav-list">
                {dashboardLinks.map(({ to, label, icon: Icon }) => (
                  <li key={to}>
                    <NavLink to={to} end className="adm-nav-link" onClick={closeOnNavigate}>
                      <Icon size={16} strokeWidth={2} aria-hidden="true" className="adm-nav-icon" />
                      <span className="adm-nav-label">{label}</span>
                      <span className="adm-tip" aria-hidden="true">{label}</span>
                    </NavLink>
                  </li>
                ))}
              </ul>
            </div>
          </div>

          <div className="adm-nav-group" role="group" aria-labelledby="org-knowledge-label">
            <h2 className="org-console-knowledge-heading">
              <ParentNavRow
                label="Knowledge & AI"
                labelId="org-knowledge-label"
                icon={BrainCircuit}
                selected={selectedParent === 'knowledge'}
                expanded={knowledgeExpanded}
                controls="org-console-knowledge-links"
                onSelect={() => setSelectedParent((value) => value === 'knowledge' ? null : 'knowledge')}
                onToggle={() => setKnowledgeExpanded((value) => !value)}
              />
            </h2>
            <div id="org-console-knowledge-links" className={`adm-nav-panel${knowledgeExpanded ? '' : ' is-collapsed'}`}>
              <ul className="adm-nav-list org-console-knowledge-list">
                <li>
                  <NavLink
                    to={ORG_HUB_PATH}
                    end
                    className="adm-nav-link org-console-hub-link"
                    data-topic-selected={topicSelected ? 'true' : undefined}
                    aria-expanded={hubExpanded}
                    aria-controls="org-console-knowledge-topics"
                    onClick={(event) => {
                      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
                      setTopicSelectedOn(null);
                      if (onKnowledgeHub) event.preventDefault();
                      if (compact && !drawerOpen) {
                        setCompact(false);
                        setKnowledgeExpanded(true);
                        setHubCollapsedOn(null);
                      } else if (onKnowledgeHub) {
                        setHubCollapsedOn(hubExpanded ? key : null);
                      }
                    }}
                  >
                    <BookOpen size={16} strokeWidth={2} aria-hidden="true" className="adm-nav-icon" />
                    <span className="adm-nav-label">Knowledge Hub</span>
                    <ChevronDown size={14} aria-hidden="true" className="adm-nav-chevron" />
                    <span className="adm-tip" aria-hidden="true">Knowledge Hub</span>
                  </NavLink>
                  <div ref={setTopicTarget} id="org-console-knowledge-topics" hidden={!hubExpanded} />
                </li>
              </ul>
            </div>
          </div>
        </nav>

        <Link to="/app" className="adm-nav-link" aria-label="User workspace" title="Switch to the user chat workspace">
          <MessageSquare size={16} strokeWidth={2} aria-hidden="true" className="adm-nav-icon" />
          <span className="adm-nav-label">User workspace</span>
          <span className="adm-tip" aria-hidden="true">User workspace</span>
        </Link>
        <div className="adm-sidebar-footer">
          <AdminProfileMenu accountLinks={accountLinks} signOutPath={signOutPathFor(user)} fallbackName="Organisation Admin" avatar={user?.avatar} />
        </div>
      </aside>
      {drawerOpen && <div className="adm-scrim" aria-hidden="true" onClick={closeDrawer} />}

      <div className="adm-main">
        <header className="adm-header">
          <button
            ref={menuRef}
            type="button"
            className="adm-icon-btn adm-menu-btn"
            aria-label="Open navigation"
            aria-controls="org-console-sidebar"
            aria-expanded={drawerOpen}
            onClick={() => setDrawerOpen(true)}
          >
            <Menu size={18} aria-hidden="true" />
          </button>
          <div className="adm-header-title">
            <span>Organisation Admin</span>
            <span className="adm-header-tag">Console</span>
          </div>
        </header>
        <main id="org-console-main" className="adm-content" tabIndex={-1}>
          <Outlet context={{ target: topicTarget, topicSelected, onTopicActivate: () => setTopicSelectedOn(key), onTopicSelected: closeOnNavigate } satisfies KnowledgeTopicSidebar} />
        </main>
      </div>
    </div>
  );
}
