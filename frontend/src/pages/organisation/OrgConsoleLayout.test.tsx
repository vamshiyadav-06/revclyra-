import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import type { User } from '../../types';

const session = vi.hoisted(() => ({ path: '/app', user: null as User | null }));
vi.mock('react-router-dom', async (importOriginal) => {
  const router = await importOriginal<typeof import('react-router-dom')>();
  return {
    ...router,
    BrowserRouter: ({ children }: { children: ReactNode }) => (
      <router.MemoryRouter initialEntries={[session.path]}>{children}</router.MemoryRouter>
    ),
  };
});
vi.mock('../../context/AuthContext', () => ({
  useAuth: () => ({ user: session.user, loading: false, logout: vi.fn() }),
}));
vi.mock('../../context/AuthProvider', () => ({
  AuthProvider: ({ children }: { children: ReactNode }) => children,
}));

const { default: App } = await import('../../App');
const member: User = { id: 'member', name: 'Test Account', email: 'account@example.test', account_type: 'organisation', org_role: 'member' };
const owner: User = { ...member, org_role: 'owner' };
const hubPath = '/app/organisation';
const adminPath = `${hubPath}/admin`;

function render(path: string, user: User | null = owner) {
  session.path = path;
  session.user = user;
  return renderToStaticMarkup(<App />);
}

// App loads its pages lazily and a static render cannot wait for them. Load the page modules these routes
// reach (including the redirect targets), then render each route a few times so every nested lazy page has
// resolved before the assertions run.
beforeAll(async () => {
  await Promise.all([
    import('../../layouts/AppLayout'), import('../ChatPage'), import('../LoginPage'), import('../OnboardingPage'),
    import('./OrgKnowledgeHubPage'), import('./OrgAdminPage'), import('./OrgLoginPage'), import('./OrgChangePasswordPage'),
  ]);
  const users = [owner, member, { ...member, account_type: 'individual' as const }, null, { ...owner, must_change_password: true }];
  for (let pass = 0; pass < 4; pass += 1) {
    for (const path of [hubPath, adminPath, `${adminPath}/activity`, `${adminPath}/settings`]) {
      for (const user of users) render(path, user);
    }
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
});

describe('Organisation Admin Console routes', () => {
  it.each([
    [adminPath, 'org-members-title'],
    [`${adminPath}/activity`, 'org-activity-title'],
    [`${adminPath}/settings`, 'org-settings-title'],
    [hubPath, 'org-hub-heading'],
  ])('highlights %s and renders the existing page inside the console', (path, heading) => {
    const html = render(path);
    const sidebar = html.slice(html.indexOf('id="org-console-sidebar"'), html.indexOf('</aside>'));
    const main = html.slice(html.indexOf('<main id="org-console-main"'));

    expect(sidebar).toContain('Organisation management');
    expect(sidebar).toContain('Knowledge &amp; AI');
    expect(sidebar).toContain('aria-expanded="true" aria-controls="org-dashboard-links"');
    expect(sidebar.match(/aria-current="page"/g)).toHaveLength(1);
    expect(sidebar).toContain(`aria-current="page" class="adm-nav-link${path === hubPath ? ' org-console-hub-link' : ''} active" href="${path}"`);
    const footer = sidebar.slice(sidebar.indexOf('adm-sidebar-footer'));
    expect(sidebar).toMatch(/<\/nav><a class="adm-nav-link" aria-label="User workspace" title="Switch to the user chat workspace" href="\/app"[^>]*>.*?<\/a><div class="adm-sidebar-footer"><div class="adm-popover-root"/);
    expect(footer).toContain('account@example.test');
    expect(html.match(/aria-label="User workspace"/g)).toHaveLength(1);
    expect(html).not.toContain('Workspace sidebar');
    expect(main).toContain(`id="${heading}"`);
    expect(main).not.toContain('role="tablist"');
  });

  it('keeps the member Knowledge Hub in the chatbot workspace', () => {
    const html = render(hubPath, member);
    expect(html).toContain('Workspace sidebar');
    expect(html).toContain('id="org-hub-heading"');
    expect(html).toContain('class="org-topic-nav"');
    expect(html).not.toContain('org-console-sidebar');
  });

  it('places the topics slot under Knowledge Hub and removes the inline panel in the console', () => {
    const html = render(hubPath);
    const sidebar = html.slice(html.indexOf('id="org-console-sidebar"'), html.indexOf('</aside>'));
    expect(sidebar).toMatch(/aria-expanded="true" aria-controls="org-console-knowledge-links"/);
    expect(sidebar).toMatch(/aria-expanded="true" aria-controls="org-console-knowledge-topics"/);
    expect(sidebar).toMatch(/Knowledge Hub<\/span><\/a><div id="org-console-knowledge-topics">/);
    expect(html).not.toContain('class="org-topic-nav"');
  });

  it('starts the Knowledge & AI hierarchy collapsed on the dashboard', () => {
    const html = render(adminPath);
    expect(html).toMatch(/aria-expanded="false" aria-controls="org-console-knowledge-links"/);
    expect(html).toMatch(/id="org-console-knowledge-links" class="adm-nav-panel is-collapsed"/);
    expect(html).toMatch(/aria-expanded="false" aria-controls="org-console-knowledge-topics"/);
    expect(html).toContain('id="org-console-knowledge-topics" hidden=""');
  });

  it('connects both parts of each parent row to the same submenu and expanded state', () => {
    const html = render(adminPath);
    expect(html).toMatch(/class="org-console-parent-label" aria-pressed="false" aria-expanded="true" aria-controls="org-dashboard-links"/);
    expect(html).toMatch(/aria-label="Collapse Admin Dashboard" aria-expanded="true" aria-controls="org-dashboard-links"/);
    expect(html).toMatch(/id="org-knowledge-label"[^>]*class="org-console-parent-label" aria-pressed="false" aria-expanded="false" aria-controls="org-console-knowledge-links"/);
    const heading = html.match(/<button id="org-knowledge-label"[^>]*>(.*?)<\/button>/)?.[1] ?? '';
    const icon = heading.match(/<svg\b[^>]*>/)?.[0] ?? '';
    for (const attribute of ['width="16"', 'height="16"', 'stroke-width="2"', 'aria-hidden="true"', 'lucide-brain-circuit', 'adm-nav-icon']) {
      expect(icon).toContain(attribute);
    }
    expect(heading.indexOf('lucide-brain-circuit')).toBeLessThan(heading.indexOf('Knowledge &amp; AI'));
    expect(heading).not.toContain('lucide-chevron-down');
    expect(html).toMatch(/<button[^>]*aria-label="Expand Knowledge &amp; AI" aria-expanded="false" aria-controls="org-console-knowledge-links">[^]*?lucide-chevron-down/);
  });

  it.each([
    ['member', member],
    ['individual', { ...member, account_type: 'individual' as const }],
    ['signed out', null],
    ['temporary password', { ...owner, must_change_password: true }],
  ])('does not expose the console or any admin panel to a %s session', (_, user) => {
    for (const path of [adminPath, `${adminPath}/activity`, `${adminPath}/settings`]) {
      const html = render(path, user);
      expect(html).not.toMatch(/org-console-sidebar|org-(members|activity|settings)-title/);
    }
  });
});
