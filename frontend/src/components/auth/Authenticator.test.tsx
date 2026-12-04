import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthenticatorField } from './AuthenticatorField';
import { apiLogin, apiAdminLogin, apiOrgLogin, apiMfaConfirm, apiMfaDisable, setStoredToken } from '../../services/api';

beforeEach(() => {
  const stored = new Map<string, string>();
  vi.stubGlobal('localStorage', { getItem: (key: string) => stored.get(key) ?? null,
    setItem: (key: string, value: string) => stored.set(key, value), removeItem: (key: string) => stored.delete(key) });
});
afterEach(() => vi.unstubAllGlobals());

describe('authenticator boundaries', () => {
  it('renders a bounded accessible factor field without persisting its value', () => {
    const html = renderToStaticMarkup(<AuthenticatorField value="" onChange={() => undefined} />);
    expect(html).toContain('for="auth-factor"');
    expect(html).toContain('autoComplete="one-time-code"');
    expect(html).toContain('maxLength="64"');
    expect(html).toContain('recovery code');
  });

  it.each([apiLogin, apiAdminLogin, apiOrgLogin])('sends the factor only in the login body and preserves challenge errors', async login => {
    const fetcher = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'Authenticator or recovery code required.' }), { status: 401 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ access_token: 'synthetic' })));
    vi.stubGlobal('fetch', fetcher);
    await expect(login('user@example.test', 'synthetic-password')).rejects.toMatchObject({ status: 401, message: 'Authenticator or recovery code required.' });
    await login('user@example.test', 'synthetic-password', undefined, '123456');
    expect(JSON.parse(fetcher.mock.calls[0][1].body)).not.toHaveProperty('mfa_code');
    expect(JSON.parse(fetcher.mock.calls[1][1].body).mfa_code).toBe('123456');
    expect(fetcher.mock.calls[1][0]).not.toContain('123456');
  });

  it.each([apiMfaConfirm, apiMfaDisable])('uses the current session and password for factor changes', async change => {
    setStoredToken('synthetic-session');
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ session: { access_token: 'replacement' } })));
    vi.stubGlobal('fetch', fetcher);
    await change('synthetic-password', '123456');
    const options = fetcher.mock.calls[0][1];
    expect(options.headers.Authorization).toBe('Bearer synthetic-session');
    expect(JSON.parse(options.body)).toEqual({ current_password: 'synthetic-password', code: '123456' });
  });
});
