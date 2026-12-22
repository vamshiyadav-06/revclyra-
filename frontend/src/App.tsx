import { lazy, Suspense } from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { AuthProvider } from './context/AuthProvider';
import { ProtectedRoute, RouteLoading } from './layouts/ProtectedRoute';
import { AdminProtectedRoute } from './layouts/AdminProtectedRoute';
import { OrgAdminRoute, OrgRoute } from './layouts/OrgRoutes';

// Each page is its own chunk, so a visitor downloads only the area they open (the admin area, the
// organisation portal and the chat workspace are never all needed at once).
const AppLayout = lazy(() => import('./layouts/AppLayout').then((m) => ({ default: m.AppLayout })));
const LandingPage = lazy(() => import('./pages/LandingPage').then((m) => ({ default: m.LandingPage })));
const FeaturesPage = lazy(() => import('./pages/FeaturesPage').then((m) => ({ default: m.FeaturesPage })));
const HowItWorksPage = lazy(() => import('./pages/HowItWorksPage').then((m) => ({ default: m.HowItWorksPage })));
const LoginPage = lazy(() => import('./pages/LoginPage').then((m) => ({ default: m.LoginPage })));
const AdminLoginPage = lazy(() => import('./pages/admin/AdminLoginPage').then((m) => ({ default: m.AdminLoginPage })));
const AdminArea = lazy(() => import('./pages/admin/AdminLayout').then((m) => ({ default: m.AdminArea })));
const OnboardingPage = lazy(() => import('./pages/OnboardingPage').then((m) => ({ default: m.OnboardingPage })));
const ChatPage = lazy(() => import('./pages/ChatPage').then((m) => ({ default: m.ChatPage })));
const ProjectPage = lazy(() => import('./pages/ProjectPage').then((m) => ({ default: m.ProjectPage })));
const SettingsPage = lazy(() => import('./pages/SettingsPage').then((m) => ({ default: m.SettingsPage })));
const ProfilePage = lazy(() => import('./pages/ProfilePage').then((m) => ({ default: m.ProfilePage })));
const SharedPromptPage = lazy(() => import('./pages/SharedPromptPage').then((m) => ({ default: m.SharedPromptPage })));
const OrganisationPortalPage = lazy(() =>
  import('./pages/organisation/OrganisationPortalPage').then((m) => ({ default: m.OrganisationPortalPage })));
const OrgLoginPage = lazy(() => import('./pages/organisation/OrgLoginPage').then((m) => ({ default: m.OrgLoginPage })));
const OrgActivatePage = lazy(() => import('./pages/organisation/OrgActivatePage').then((m) => ({ default: m.OrgActivatePage })));
const OrgChangePasswordPage = lazy(() =>
  import('./pages/organisation/OrgChangePasswordPage').then((m) => ({ default: m.OrgChangePasswordPage })));
const OrgKnowledgeHubPage = lazy(() =>
  import('./pages/organisation/OrgKnowledgeHubPage').then((m) => ({ default: m.OrgKnowledgeHubPage })));
const OrgAdminPage = lazy(() => import('./pages/organisation/OrgAdminPage').then((m) => ({ default: m.OrgAdminPage })));

export default function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <Suspense fallback={<RouteLoading />}>
        <Routes>
          {/* Public Landing & Marketing */}
          <Route path="/" element={<LandingPage />} />
          <Route path="/features" element={<FeaturesPage />} />
          <Route path="/how-it-works" element={<HowItWorksPage />} />
          <Route path="/login" element={<LoginPage />} />
          <Route path="/share/:token" element={<SharedPromptPage />} />

          {/* Organisation Portal (public) and the forced password change for organisation members */}
          <Route path="/organisation" element={<OrganisationPortalPage />} />
          <Route path="/organisation/login" element={<OrgLoginPage />} />
          <Route path="/organisation/activate" element={<OrgActivatePage />} />
          <Route
            path="/organisation/change-password"
            element={
              <ProtectedRoute>
                <OrgChangePasswordPage />
              </ProtectedRoute>
            }
          />

          {/* Dedicated Super Admin Authentication Gateway */}
          <Route path="/admin/login" element={<AdminLoginPage />} />
          <Route path="/admin-login" element={<Navigate to="/admin/login" replace />} />

          {/* Dedicated Super Admin area (Strictly Admin Protected): one layout, one route per section */}
          <Route
            path="/admin/*"
            element={
              <AdminProtectedRoute>
                <AdminArea />
              </AdminProtectedRoute>
            }
          />

          {/* Onboarding */}
          <Route
            path="/onboarding"
            element={
              <ProtectedRoute>
                <OnboardingPage />
              </ProtectedRoute>
            }
          />

          {/* Authenticated Workspace */}
          <Route
            path="/app"
            element={
              <ProtectedRoute>
                <AppLayout />
              </ProtectedRoute>
            }
          >
            <Route index element={<ChatPage />} />
            <Route path="chat/:conversationId" element={<ChatPage />} />
            {/* Direct documents route is strictly blocked for non-admin and redirects to the admin documents page */}
            <Route
              path="documents"
              element={
                <AdminProtectedRoute>
                  <Navigate to="/admin/documents" replace />
                </AdminProtectedRoute>
              }
            />
            <Route path="projects/:projectId" element={<ProjectPage />} />
            {/* Organisation accounts only; the admin dashboard needs org_role owner or admin */}
            <Route
              path="organisation"
              element={
                <OrgRoute>
                  <OrgKnowledgeHubPage />
                </OrgRoute>
              }
            />
            <Route
              path="organisation/admin/:section?"
              element={
                <OrgAdminRoute>
                  <OrgAdminPage />
                </OrgAdminRoute>
              }
            />
            <Route path="settings" element={<SettingsPage />} />
            <Route path="profile" element={<ProfilePage />} />
            <Route path="*" element={<Navigate to="/app" replace />} />
          </Route>

          {/* Catch-all redirect to Landing */}
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
        </Suspense>
      </BrowserRouter>
    </AuthProvider>
  );
}
