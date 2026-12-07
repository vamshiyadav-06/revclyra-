import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../context/AuthContext', () => ({
  useAuth: () => ({ user: { id: 'admin-1', email: 'admin@clyptus.example', name: 'Super Admin', is_admin: true }, logout: vi.fn() }),
}));
// The document manager has its own data loading; it is not part of this test.
vi.mock('../DocumentManagementPage', () => ({ DocumentManagementPage: () => <div>documents page</div> }));

const { AdminLayout } = await import('./AdminLayout');
const { adminChildRoutes } = await import('./adminRoutes');
const { initialsFor } = await import('../../components/admin/shell/initials');

const render = (path: string) =>
  renderToStaticMarkup(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/admin" element={<AdminLayout />}>
          {adminChildRoutes()}
        </Route>
      </Routes>
    </MemoryRouter>,
  );

const tags = (html: string, tag: string) => [...html.matchAll(new RegExp(`<${tag}\\b[^>]*>`, 'g'))].map(([match]) => match);
const attr = (tagHtml: string, name: string) => tagHtml.match(new RegExp(`${name}="([^"]*)"`))?.[1] ?? null;

const currentLinks = (html: string) => tags(html, 'a').filter((a) => a.includes('aria-current="page"')).map((a) => attr(a, 'href'));
const groupToggles = (html: string) =>
  Object.fromEntries(
    tags(html, 'button')
      .filter((button) => attr(button, 'aria-controls')?.startsWith('adm-nav-'))
      .map((button) => [attr(button, 'aria-controls')!.replace('adm-nav-', ''), attr(button, 'aria-expanded') === 'true']),
  );

describe('Super Admin layout', () => {
  const html = render('/admin/organisations');

  it('explains that login lockouts apply to users and exempt super admins', () => {
    const lockouts = render('/admin/lockouts');
    expect(lockouts).toContain('failed passwords a user account is locked.');
    expect(lockouts).toContain('Super admin accounts are exempt.');
  });

  it('highlights exactly one page: the current one', () => {
    expect(currentLinks(html)).toEqual(['/admin/organisations']);
  });

  it('shows the sidebar categories with the active category open', () => {
    expect(groupToggles(html)).toEqual({ access: true, knowledge: true, platform: true });
    expect(html).toContain('id="adm-nav-access"');
    for (const label of ['Dashboard', 'User &amp; Access Management', 'Knowledge &amp; AI', 'Platform Management', 'System configuration', 'Login lockouts', 'Retrieval sandbox']) {
      expect(html).toContain(label);
    }
  });

  it('highlights BRIM (and only BRIM) inside a BRIM folder', () => {
    const folderHtml = render('/admin/brim/ci');
    expect(currentLinks(folderHtml)).toEqual(['/admin/brim']);
    expect(groupToggles(folderHtml).knowledge).toBe(true);
    expect(currentLinks(render('/admin/brim'))).toEqual(['/admin/brim']);
  });

  it('removes the old duplicate section toggles from the content area', () => {
    expect(html).not.toContain('admin-accounts-options');
    expect(html).not.toContain('admin-knowledge-options');
  });

  it('uses the static RC logo and RevClyra wordmark', () => {
    expect(tags(html, 'img').some((img) => attr(img, 'src')?.includes('signature-rc.svg'))).toBe(true);
    expect(html).toContain('>RevClyra</span>');
  });

  it('keeps the sign-in switch and notifications in the header', () => {
    const header = html.slice(html.indexOf('<header'), html.indexOf('</header>'));
    const toggle = tags(header, 'button').find((b) => attr(b, 'aria-label') === 'Enable new user sign-in');
    expect(toggle).toBeDefined();
    expect(attr(toggle!, 'role')).toBe('switch');
    expect(header).toContain('Loading sign-up…');
    expect(tags(header, 'a').some((a) => attr(a, 'href') === '/app')).toBe(false);
    expect(tags(header, 'button').some((b) => attr(b, 'aria-label') === 'Notifications')).toBe(true);
  });

  it('puts the account menu at the bottom of the sidebar, like the chat workspace', () => {
    const isAccountButton = (b: string) => attr(b, 'aria-label') === 'Account menu for Super Admin';
    const sidebar = html.slice(html.indexOf('<aside'), html.indexOf('</aside>'));
    const header = html.slice(html.indexOf('<header'), html.indexOf('</header>'));
    expect(tags(header, 'button').some(isAccountButton)).toBe(false);
    expect(tags(sidebar, 'button').filter(isAccountButton)).toHaveLength(1);
    // After the navigation, with the signed-in name and email visible.
    const footer = sidebar.slice(sidebar.indexOf('adm-sidebar-footer'));
    expect(sidebar.indexOf('</nav>')).toBeLessThan(sidebar.indexOf('adm-sidebar-footer'));
    expect(footer).toContain('Super Admin');
    expect(footer).toContain('admin@clyptus.example');
  });

  it('puts the single workspace link above the divider and removes the standalone Settings row', () => {
    const sidebar = html.slice(html.indexOf('<aside'), html.indexOf('</aside>'));
    expect(tags(html, 'a').filter((a) => attr(a, 'href') === '/app')).toHaveLength(1);
    expect(sidebar).toMatch(/<\/nav><a class="adm-nav-link"[^>]*href="\/app"[^>]*>.*?<span class="adm-nav-label">User workspace<\/span>.*?<\/a><div class="adm-sidebar-footer"><div class="adm-popover-root"/);
    expect(sidebar).not.toContain('href="/admin/settings"');
  });

  it('opens Settings inside the admin portal by its retained route', () => {
    // The shared Settings page reads the saved theme while rendering; Node has no localStorage.
    vi.stubGlobal('localStorage', { getItem: () => null, setItem: () => undefined, removeItem: () => undefined });
    let settingsHtml: string;
    try {
      settingsHtml = render('/admin/settings');
    } finally {
      vi.unstubAllGlobals();
    }
    expect(settingsHtml).toContain('class="adm-shell');
    expect(settingsHtml).toMatch(/<h1>Settings<\/h1>/);
    for (const section of ['Account', 'Appearance', 'Sign out', 'Delete account']) expect(settingsHtml).toMatch(new RegExp(`<h2[^>]*>${section}</h2>`));
    expect(currentLinks(settingsHtml)).toEqual([]);
  });

  it('opens Your Profile inside the admin portal', () => {
    const profileHtml = render('/admin/profile');
    expect(profileHtml).toContain('class="adm-shell');
    const headings = Array.from(profileHtml.matchAll(/<h1>(.*?)<\/h1>/g), ([, heading]) =>
      heading.replace(/<[^>]*>/g, '').trim());
    expect(headings).toContain('Profile');
    expect(currentLinks(profileHtml)).toEqual([]);
  });

  it('renders the Organisations page with its actions and status filter', () => {
    expect(html).toContain('Organisation Management');
    expect(html).toContain('Create organisation');
    for (const status of ['All', 'Requested', 'Pending activation', 'Active', 'Suspended', 'Deactivated', 'Rejected']) {
      expect(html).toMatch(new RegExp(`aria-pressed="(true|false)">${status}</button>`));
    }
    expect(html).not.toContain('Inspect chunks');
    expect(html).not.toContain('documents page');
  });

  it('shows no number in the status tiles before real data arrives', () => {
    expect(html).not.toContain('adm-tile-value');
    expect(html).toContain('Total organisations: loading');
  });
});

describe('Super Admin routes', () => {
  it('opens the Dashboard at /admin with live-data tiles in their loading state', () => {
    const html = render('/admin');
    expect(currentLinks(html)).toEqual(['/admin']);
    expect(html).toContain('Platform overview');
    expect(html).not.toContain('adm-tile-value');
    expect(html).not.toContain('Organisation Management');
  });

  it('opens the knowledge pages with their category open and only that page highlighted', () => {
    const html = render('/admin/sandbox');
    expect(currentLinks(html)).toEqual(['/admin/sandbox']);
    expect(groupToggles(html).knowledge).toBe(true);
    expect(html).toContain('Inspect chunks');
    expect(html).not.toContain('Organisation Management');
  });

  it('gives login lockouts their own page', () => {
    const html = render('/admin/lockouts');
    expect(currentLinks(html)).toEqual(['/admin/lockouts']);
    expect(html).toContain('id="auth-controls-heading"');
    expect(html).toContain('Login lockouts');
  });

  it('serves documents and individual users at their own URLs', () => {
    expect(render('/admin/documents')).toContain('documents page');
    expect(render('/admin/users')).toContain('Individual User Management');
  });
});

describe('initialsFor', () => {
  it('builds avatar initials from a name or email', () => {
    expect(initialsFor('Super Admin')).toBe('SA');
    expect(initialsFor('vamshi')).toBe('VA');
    expect(initialsFor('admin@clyptus.example')).toBe('AD');
    expect(initialsFor('')).toBe('SA');
  });
});
