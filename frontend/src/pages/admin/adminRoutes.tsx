import type { ReactElement } from 'react';
import { Navigate, Route } from 'react-router-dom';
import { ALL_ADMIN_PAGES, ADMIN_ROOT, type AdminPageId } from '../../components/admin/shell/adminNav';
import { OrganisationsAdminPanel } from '../../components/admin/OrganisationsAdminPanel';
import { AuthenticationControls } from '../../components/admin/AuthenticationControls';
import { DocumentManagementPage } from '../DocumentManagementPage';
import { AdminOverviewPage } from './AdminOverviewPage';
import { AdminUsersPage } from './AdminUsersPage';
import { AdminSourcesPage } from './AdminSourcesPage';
import { AdminSandboxPage } from './AdminSandboxPage';
import { AdminSystemPage } from './AdminSystemPage';
import { AdminBrimPage } from './AdminBrimPage';
import { AdminBrimFolderPage } from './AdminBrimFolderPage';
import { AdminKnowledgePage } from './AdminKnowledgePage';
import { AdminGithubIngestionPage } from './AdminGithubIngestionPage';
import { AdminLlmResourcesPage } from './AdminLlmResourcesPage';
import { AdminTokenOptimizerPage } from './AdminTokenOptimizerPage';
import { SettingsPage } from '../SettingsPage';
import { ProfilePage } from '../ProfilePage';

/**
 * One element per navigation entry. Typed by AdminPageId, so adding a sidebar entry without a page (or a
 * page without an entry) fails the type check: the sidebar can never point at a placeholder.
 */
export const ADMIN_PAGE_ELEMENTS: Record<AdminPageId, ReactElement> = {
  dashboard: <AdminOverviewPage />,
  organisations: <OrganisationsAdminPanel />,
  users: <AdminUsersPage />,
  lockouts: <AuthenticationControls />,
  brim: <AdminBrimPage />,
  documents: <DocumentManagementPage />,
  knowledge: <AdminKnowledgePage />,
  github: <AdminGithubIngestionPage />,
  sources: <AdminSourcesPage />,
  sandbox: <AdminSandboxPage />,
  system: <AdminSystemPage />,
  llmResources: <AdminLlmResourcesPage />,
  tokenOptimizer: <AdminTokenOptimizerPage />,
};

/** Path of a page relative to /admin ('' for the Dashboard). */
export const relativeAdminPath = (to: string) => to.slice(ADMIN_ROOT.length).replace(/^\//, '');

/** Child routes of the /admin layout route (App.tsx). Unknown /admin paths return to the Dashboard. */
export function adminChildRoutes(): ReactElement[] {
  return [
    ...ALL_ADMIN_PAGES.map((page) => {
      const path = relativeAdminPath(page.to);
      return path === '' ? (
        <Route key={page.id} index element={ADMIN_PAGE_ELEMENTS[page.id]} />
      ) : (
        <Route key={page.id} path={path} element={ADMIN_PAGE_ELEMENTS[page.id]} />
      );
    }),
    <Route key="brim-folder" path="brim/:category" element={<AdminBrimFolderPage />} />,
    // The shared account pages, inside the admin shell (ADMIN_ACCOUNT_LINKS). Signing out here returns to the admin sign-in.
    <Route key="settings" path="settings" element={<SettingsPage signOutPath="/admin/login" />} />,
    <Route key="profile" path="profile" element={<ProfilePage />} />,
    <Route key="unknown" path="*" element={<Navigate to={ADMIN_ROOT} replace />} />,
  ];
}
