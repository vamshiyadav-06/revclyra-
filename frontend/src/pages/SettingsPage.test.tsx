import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SettingsPage } from './SettingsPage';
import type { User } from '../types';

const auth = vi.hoisted(() => ({ user: { id: 'theme-user', name: 'Test' } as Partial<User> }));

vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({ ...auth, logout: vi.fn(), deleteAccount: vi.fn() }),
}));

afterEach(() => vi.unstubAllGlobals());

describe('Settings appearance', () => {
  it.each([
    [null, 'Light'],
    ['invalid', 'Light'],
    ['light', 'Light'],
    ['dark', 'Dark'],
    ['system', 'System'],
  ])('selects %s preference as %s', (saved, expected) => {
    const getItem = vi.fn(() => saved);
    vi.stubGlobal('localStorage', { getItem });
    const html = renderToStaticMarkup(<MemoryRouter><SettingsPage /></MemoryRouter>);
    // The key public/theme-init.js and AppLayout apply; a per-account key would be lost on reload,
    // because theme-init.js runs before anyone is signed in.
    expect(getItem).toHaveBeenCalledWith('clyptus-appearance');
    const selected = html.match(/<button[^>]* class="appearance-option cursor-pointer selected"[^>]*>(.*?)<\/button>/)?.[1];
    expect(selected).toContain(`<span>${expected}</span>`);
  });

  it.each([
    [{ is_admin: true }, 'Super Admin'],
    [{ account_type: 'organisation', org_role: 'admin' }, 'Organisation Admin'],
    [{ account_type: 'organisation', org_role: 'member' }, 'Organisation User'],
    [{ account_type: 'individual' }, 'Individual User'],
  ] as const)('renders the shared settings and password-confirmed deletion for %s', (account, role) => {
    vi.stubGlobal('localStorage', { getItem: () => null });
    auth.user = { id: 'test-user', name: 'Test Person', email: 'person@example.test', ...account };
    const html = renderToStaticMarkup(<MemoryRouter><SettingsPage /></MemoryRouter>);
    const sections = Array.from(html.matchAll(/<h2[^>]*>([^<]+)<\/h2>/g), ([, heading]) => heading);
    expect(sections).toEqual(['Account', 'Authenticator security', 'Language preferences', 'Token savings', 'Saved memory', 'Appearance', 'Sign out', 'Delete account', 'Delete your account?']);
    expect(html).toContain(`>${role}</span>`);
    expect(html).toContain('person@example.test');
    expect(html).toMatch(/<input[^>]*type="password"[^>]*required/);
    expect(html).toContain('permanently delete your RevClyra account');
  });
});
