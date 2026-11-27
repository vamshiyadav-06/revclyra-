import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { SESSION_EXPIRED_MESSAGE, expiredSessionError } from './sessionExpired';

vi.mock('../../context/AuthContext', () => ({
  useAuth: () => ({ user: null, login: vi.fn(), register: vi.fn(), orgLogin: vi.fn(), logout: vi.fn() }),
}));

const { LoginPage } = await import('../../pages/LoginPage');
const { OrgLoginPage } = await import('../../pages/organisation/OrgLoginPage');

describe('expired-session message on the sign-in pages (one shared rule, audit FE-18)', () => {
  it('is shown only when the page is opened with ?expired', () => {
    expect(expiredSessionError(new URLSearchParams('expired=1'))).toBe(SESSION_EXPIRED_MESSAGE);
    expect(expiredSessionError(new URLSearchParams('mode=register'))).toBeNull();
  });

  it.each([
    ['individual', () => <LoginPage />, '/login'],
    ['organisation', () => <OrgLoginPage />, '/organisation/login'],
  ])('the %s sign-in page shows it after an expired session', (_name, page, path) => {
    const withExpired = renderToStaticMarkup(<MemoryRouter initialEntries={[`${path}?expired=1`]}>{page()}</MemoryRouter>);
    const without = renderToStaticMarkup(<MemoryRouter initialEntries={[path]}>{page()}</MemoryRouter>);
    expect(withExpired).toContain(SESSION_EXPIRED_MESSAGE);
    expect(without).not.toContain(SESSION_EXPIRED_MESSAGE);
  });
});
