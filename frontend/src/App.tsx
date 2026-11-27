import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { AuthProvider } from './context/AuthContext';
import { ProtectedRoute } from './layouts/ProtectedRoute';
import { AdminProtectedRoute } from './layouts/AdminProtectedRoute';
import { OrgAdminRoute, OrgRoute } from './layouts/OrgRoutes';
import { AppLayout } from './layouts/AppLayout';
import { LandingPage } from './pages/LandingPage';
import { FeaturesPage } from './pages/FeaturesPage';
import { HowItWorksPage } from './pages/HowItWorksPage';
import { LoginPage } from './pages/LoginPage';
import { AdminLoginPage } from './pages/admin/AdminLoginPage';
import { AdminLayout } from './pages/admin/AdminLayout';
import { adminChildRoutes } from './pages/admin/adminRoutes';
import { OnboardingPage } from './pages/OnboardingPage';
import { ChatPage } from './pages/ChatPage';
import { ProjectPage } from './pages/ProjectPage';
import { SettingsPage } from './pages/SettingsPage';
import { ProfilePage } from './pages/ProfilePage';
import { SharedPromptPage } from './pages/SharedPromptPage';
import { OrganisationPortalPage } from './pages/organisation/OrganisationPortalPage';
import { OrgLoginPage } from './pages/organisation/OrgLoginPage';
import { OrgActivatePage } from './pages/organisation/OrgActivatePage';
import { OrgChangePasswordPage } from './pages/organisation/OrgChangePasswordPage';
import { OrgKnowledgeHubPage } from './pages/organisation/OrgKnowledgeHubPage';
import { OrgAdminPage } from './pages/organisation/OrgAdminPage';

export default function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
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
            path="/admin"
            element={
              <AdminProtectedRoute>
                <AdminLayout />
              </AdminProtectedRoute>
            }
          >
            {adminChildRoutes()}
          </Route>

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
      </BrowserRouter>
    </AuthProvider>
  );
}
