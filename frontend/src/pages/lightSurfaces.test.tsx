import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

const auth = vi.hoisted(() => ({
  user: { id: 'user-1', email: 'user@example.com', name: 'User', is_admin: false },
  token: 'test-token',
  loading: false,
  logout: vi.fn(),
  adminLogin: vi.fn(),
}));
vi.mock('../context/AuthContext', () => ({ useAuth: () => auth }));

const { AdminLoginPage } = await import('./admin/AdminLoginPage');
const { AdminProtectedRoute } = await import('../layouts/AdminProtectedRoute');
const { AssistantGuideModal } = await import('../components/ui/AssistantGuideModal');

const render = (element: React.ReactNode) => renderToStaticMarkup(<MemoryRouter>{element}</MemoryRouter>);

afterEach(() => {
  auth.loading = false;
  vi.unstubAllGlobals();
});

describe('light surfaces outside the main workspace', () => {
  it('renders the admin sign-in page and fields with light backgrounds and dark text', () => {
    vi.stubGlobal('window', { location: { search: '' } });
    const html = render(<AdminLoginPage />);
    expect(html).toContain('min-h-screen bg-canvas text-ink');
    expect(html).toContain('bg-panel backdrop-blur-xl border border-divider');
    expect(html).toMatch(/<input[^>]*bg-input border border-control[^>]*text-ink/);
  });

  it('renders the admin loading screen in light mode', () => {
    auth.loading = true;
    const html = render(<AdminProtectedRoute><div>Admin content</div></AdminProtectedRoute>);
    expect(html).toContain('min-h-screen bg-canvas');
    expect(html).not.toContain('Admin content');
  });

  it('renders the admin access-denied screen in light mode without granting access', () => {
    const html = render(<AdminProtectedRoute><div>Admin content</div></AdminProtectedRoute>);
    expect(html).toContain('min-h-screen bg-canvas');
    expect(html).toContain('Administrator Privileges Required');
    expect(html).not.toContain('Admin content');
  });

  it('renders the Guide modal with light cards and readable text', () => {
    const html = render(<AssistantGuideModal isOpen onClose={vi.fn()} />);
    expect(html).toContain('bg-panel border border-divider');
    expect(html).toContain('text-ink');
  });
});
