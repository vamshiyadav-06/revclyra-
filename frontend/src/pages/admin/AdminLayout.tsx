import { Suspense, useEffect, useState } from 'react';
import { Outlet, Route, Routes, useLocation } from 'react-router-dom';
import { adminChildRoutes } from './adminRoutes';
import { AdminSidebar } from '../../components/admin/shell/AdminSidebar';
import { AdminHeader } from '../../components/admin/shell/AdminHeader';
import { adminPageTitle } from '../../components/admin/shell/adminNav';
import { usePersistentState } from '../../components/admin/shell/usePersistentState';
import { useAppearance } from '../../hooks/useAppearance';
import { PageMeta } from '../../components/ui/PageMeta';
import '../../components/organisation/organisation.css';
import '../../components/admin/shell/admin-shell.css';

/**
 * Super Admin shell: fixed sidebar, top bar and the routed page. Rendered inside AdminProtectedRoute
 * (App.tsx), so authentication and the admin check are unchanged.
 */
export function AdminLayout() {
  const { pathname } = useLocation();
  const [compact, setCompact] = usePersistentState('clyptus-admin-sidebar-compact', false);
  // The mobile drawer is open only for the page it was opened on, so any navigation closes it.
  const [navOpenOn, setNavOpenOn] = useState<string | null>(null);
  const navOpen = navOpenOn === pathname;
  const setNavOpen = (open: boolean) => setNavOpenOn(open ? pathname : null);
  useAppearance(); // keeps light/dark in sync with Settings while on admin pages

  useEffect(() => {
    if (!navOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setNavOpenOn(null);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [navOpen]);

  return (
    <div className={`adm-shell${compact ? ' is-compact' : ''}${navOpen ? ' is-nav-open' : ''}`}>
      <PageMeta
        title={adminPageTitle(pathname)}
        description="RevClyra Super Admin control centre for organisations, users, knowledge base and platform configuration."
      />
      <a href="#adm-main" className="adm-skip">
        Skip to content
      </a>

      <AdminSidebar
        compact={compact}
        onToggleCompact={() => setCompact((value) => !value)}
        mobileOpen={navOpen}
        onClose={() => setNavOpen(false)}
      />
      {navOpen && <div className="adm-scrim" aria-hidden="true" onClick={() => setNavOpen(false)} />}

      <div className="adm-main">
        <AdminHeader menuOpen={navOpen} onMenu={() => setNavOpen(!navOpen)} />
        <main id="adm-main" className="adm-content" tabIndex={-1}>
          <Suspense fallback={null}>
            <Outlet />
          </Suspense>
        </main>
      </div>
    </div>
  );
}

/**
 * The whole admin area under App's `/admin/*` route. App loads this module lazily, so the admin pages are a
 * separate chunk that regular users never download.
 */
export function AdminArea() {
  return (
    <Routes>
      <Route element={<AdminLayout />}>{adminChildRoutes()}</Route>
    </Routes>
  );
}
