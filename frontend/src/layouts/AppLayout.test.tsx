import { readFileSync } from 'node:fs';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { User } from '../types';
import { userStorageKey } from '../services/userStorage';

const auth = vi.hoisted(() => ({ user: null as User | null }));
vi.mock('../context/AuthContext', () => ({ useAuth: () => ({ user: auth.user, logout: vi.fn() }) }));
vi.mock('../services/projectService', () => ({
  PROJECTS_CHANGED: 'test:projects-changed',
  projectService: { list: () => Promise.resolve([]) },
}));

const { AppLayout } = await import('./AppLayout');

afterEach(() => vi.unstubAllGlobals());

const renderLayout = (user: User, path = '/app/settings') => {
  auth.user = user;
  const html = renderToStaticMarkup(
    <MemoryRouter initialEntries={[path]}>
      <AppLayout />
    </MemoryRouter>,
  );
  return html;
};

describe('AppLayout sidebar navigation', () => {
  it('starts Projects collapsed with an accessible toggle and keeps project creation outside the hidden list', () => {
    const html = renderLayout({ id: 'i', email: 'i@x.com', name: 'I' });
    expect(html).toMatch(/<button[^>]*aria-expanded="false" aria-controls="sidebar-project-list"[^>]*><span>Projects<\/span>/);
    expect(html).toContain('<div id="sidebar-project-list" hidden="">');
    expect(html.indexOf('aria-label="Create a project"')).toBeLessThan(html.indexOf('id="sidebar-project-list"'));
  });

  it('restores Projects separately from Chats and only for its owning profile', () => {
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => ({
        [userStorageKey('one', 'projects_expanded')]: 'true',
        [userStorageKey('one', 'chat_history_expanded')]: 'false',
      } as Record<string, string>)[key] ?? null,
    });
    const one = renderLayout({ id: 'one', email: 'one@x.com', name: 'One' });
    expect(one).toMatch(/aria-expanded="true" aria-controls="sidebar-project-list"/);
    expect(one).toContain('<div id="sidebar-project-list">');
    expect(one).toContain('<details class="sidebar-chats">');
    expect(renderLayout({ id: 'two', email: 'two@x.com', name: 'Two' })).toContain('<div id="sidebar-project-list" hidden="">');
  });

  it('opens the recent Chats at sign-in (nothing saved yet), with Projects outside the dropdown', () => {
    const html = renderLayout({ id: 'i', email: 'i@x.com', name: 'I' });
    expect(html).toContain('<details class="sidebar-chats" open="">');
    expect(html).toMatch(/<summary[^>]*aria-controls="sidebar-chat-list"[^>]*><span>Chats<\/span>/);
    expect(html).toContain('id="sidebar-chat-list"');
    expect(html.indexOf('</details>')).toBeLessThan(html.indexOf('aria-label="Create a project"'));
  });

  it('restores the signed-in account dropdown choice without applying it to other profiles', () => {
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => key === userStorageKey('one', 'chat_history_expanded') ? 'false' : null,
    });
    expect(renderLayout({ id: 'one', email: 'one@x.com', name: 'One' })).toContain('<details class="sidebar-chats">');
    expect(renderLayout({ id: 'two', email: 'two@x.com', name: 'Two' })).toContain('<details class="sidebar-chats" open="">');
  });

  it('keeps the recent Chats open when browser storage is unavailable', () => {
    vi.stubGlobal('localStorage', { getItem: () => { throw new Error('Storage blocked'); } });
    expect(renderLayout({ id: 'one', email: 'one@x.com', name: 'One' })).toContain('<details class="sidebar-chats" open="">');
  });

  it('opens Chats again at the next sign-in, because sign-out clears the saved choice', () => {
    const provider = readFileSync(new URL('../context/AuthProvider.tsx', import.meta.url), 'utf-8');
    expect(provider).toMatch(/const clearSession = \(\): void => \{[\s\S]*?clearCurrentUserStorage\(\);/);
    expect(provider).toMatch(/const clearCurrentUserStorage = \(\) => \{\s*if \(userIdRef\.current\) clearUserStorage\(userIdRef\.current\);/);
  });

  it('keeps a saved collapsed choice when the workspace remounts', () => {
    vi.stubGlobal('localStorage', { getItem: () => 'false' });
    expect(renderLayout({ id: 'one', email: 'one@x.com', name: 'One' })).toContain('<details class="sidebar-chats">');
  });

  it('shows the transparent static RC and RevClyra wordmark together and keeps the collapse control', () => {
    const html = renderLayout({ id: 'i', email: 'i@x.com', name: 'I' });
    const header = html.slice(html.indexOf('sidebar-top-header'), html.indexOf('sidebar-history-area'));
    expect(header).toMatch(/<a[^>]*aria-label="RevClyra home"[^>]*href="\/app"[^>]*><img src="[^"]*signature-rc\.svg[^"]*" alt="" class="size-8 shrink-0 object-contain"\/><span[^>]*product-brand-wordmark[^>]*>RevClyra<\/span><\/a>/);
    expect(header).not.toMatch(/clyptusap-logo|signature-rc-loader/);
    expect(header).toContain('aria-label="Collapse sidebar"');
  });

  it('provides an accessible desktop divider with the saved profile width', () => {
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => key === userStorageKey('one', 'sidebar_width') ? '312' : null,
    });
    const html = renderLayout({ id: 'one', email: 'one@x.com', name: 'One' });
    expect(html).toContain('style="--sidebar-width:312px"');
    expect(html).toMatch(/role="separator" aria-label="Resize chat sidebar" aria-controls="workspace-sidebar" aria-orientation="vertical" aria-valuemin="220" aria-valuemax="420" aria-valuenow="312" tabindex="0"/);
    expect(renderLayout({ id: 'two', email: 'two@x.com', name: 'Two' })).toContain('style="--sidebar-width:260px"');
  });

  it('uses the same sidebar brand and keeps the organisation launch route in chat workspaces', () => {
    const html = renderLayout({ id: 'm', email: 'm@x.com', name: 'M', account_type: 'organisation', org_role: 'member' }, '/app/chat/c1');
    expect(html).toMatch(/aria-label="RevClyra home"[^>]*href="\/app\/organisation"/);
  });

  it('shows no initial-letter avatar in the top bar (the profile card in the sidebar keeps it)', () => {
    const html = renderLayout({ id: 'e', email: 'e@x.com', name: 'Eve' });
    expect(html).not.toContain('top-avatar');
    expect(html).toContain('chatgpt-avatar');
    expect(html).toContain('New chat');
  });

  const sidebarFooter = (html: string) => html.slice(html.indexOf('sidebar-bottom-section'), html.indexOf('</aside>'));

  it.each<User>([
    { id: 'individual', email: 'i@x.com', name: 'I', account_type: 'individual' },
    { id: 'member', email: 'm@x.com', name: 'M', account_type: 'organisation', org_role: 'member' },
    { id: 'owner', email: 'o@x.com', name: 'O', account_type: 'organisation', org_role: 'owner' },
    { id: 'org-admin', email: 'a@x.com', name: 'A', account_type: 'organisation', org_role: 'admin' },
    { id: 'super-admin', email: 's@x.com', name: 'S', is_admin: true },
  ])('omits the Guide and Settings sidebar shortcuts for $id', (user) => {
    const footer = sidebarFooter(renderLayout(user, '/app'));
    expect(footer).not.toContain('SAP + BRIM Guide');
    expect(footer).not.toContain('href="/app/settings"');
  });

  it('places the individual profile directly below the divider', () => {
    const footer = sidebarFooter(renderLayout({ id: 'i', email: 'i@x.com', name: 'I', account_type: 'individual' }, '/app'));
    expect(footer).toMatch(/^sidebar-bottom-section"><div[^>]*><button class="chatgpt-profile-btn"/);
  });

  it('gives organisation members a way back to the Knowledge Hub, without the admin dashboard', () => {
    const html = sidebarFooter(renderLayout({ id: 'm', email: 'm@x.com', name: 'M', account_type: 'organisation', org_role: 'member' }, '/app'));
    expect(html).toMatch(/^sidebar-bottom-section"><a[^>]*href="\/app\/organisation"[^>]*>[\s\S]*?Knowledge Hub<\/span><\/a><div[^>]*><button class="chatgpt-profile-btn"/);
    expect(html).not.toContain('href="/app/organisation/admin"');
    expect(html).not.toContain('Admin Dashboard');
  });

  it.each(['admin', 'owner'] as const)('shows only the console shortcut above the organisation %s profile', (role) => {
    const html = renderLayout({ id: role, email: `${role}@x.com`, name: role, account_type: 'organisation', org_role: role }, '/app');
    const bottom = sidebarFooter(html);
    expect(bottom).toMatch(/^sidebar-bottom-section"><a[^>]*href="\/app\/organisation\/admin"[^>]*>[\s\S]*?Admin Dashboard<\/span><\/a><div[^>]*><button class="chatgpt-profile-btn"/);
    expect(html.match(/href="\/app\/organisation\/admin"/g)).toHaveLength(1);
    expect(html).not.toContain('href="/admin"');
    expect(html).not.toContain('Knowledge Hub');
  });

  it('keeps the Admin Dashboard shortcut for super admins', () => {
    const footer = sidebarFooter(renderLayout({ id: 'a', email: 'a@x.com', name: 'A', is_admin: true }, '/app'));
    expect(footer).toMatch(/^sidebar-bottom-section"><a[^>]*href="\/admin"[^>]*>[\s\S]*?Admin Dashboard<\/span><\/a><div[^>]*><button class="chatgpt-profile-btn"/);
    expect(footer).not.toContain('href="/app/organisation/admin"');
  });
});
