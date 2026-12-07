import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../context/AuthContext', () => ({
  useAuth: () => ({ user: null, token: null, adminLogin: vi.fn() }),
}));

vi.mock('../../components/auth/useSignInForm', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../components/auth/useSignInForm')>();
  return {
    useSignInForm: (search: URLSearchParams) => ({
      ...original.useSignInForm(search),
      // A stale lockout state must never make the super admin enter an unlock key.
      unlockRequired: true,
      mfaRequired: true,
    }),
  };
});

const { AdminLoginPage } = await import('./AdminLoginPage');

describe('Super admin sign-in', () => {
  const render = () => renderToStaticMarkup(
    <MemoryRouter initialEntries={['/admin/login']}><AdminLoginPage /></MemoryRouter>,
  );

  it('requires credentials without offering an account unlock key', () => {
    const html = render();
    expect(html).toContain('autoComplete="username"');
    expect(html).toContain('autoComplete="current-password"');
    expect(html).not.toContain('admin-unlock-key');
    expect(html).not.toContain('One-time administrator unlock key');
  });

  it('continues to request an authenticator or recovery code when MFA is required', () => {
    const html = render();
    expect(html).toContain('Authenticator or recovery code');
    expect(html).toMatch(/<input[^>]*id="auth-factor"[^>]*required=""/);
  });
});
