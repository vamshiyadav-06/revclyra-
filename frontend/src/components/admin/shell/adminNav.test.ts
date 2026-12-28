import { describe, expect, it } from 'vitest';
import { ADMIN_ACCOUNT_LINKS, ADMIN_HOME, ADMIN_NAV_GROUPS, ALL_ADMIN_PAGES, adminPageTitle, findAdminPage, groupForPath } from './adminNav';
import { ADMIN_PAGE_ELEMENTS, relativeAdminPath } from '../../../pages/admin/adminRoutes';

describe('Super Admin navigation config', () => {
  it('has unique ids and paths, all inside /admin', () => {
    const ids = ALL_ADMIN_PAGES.map((page) => page.id);
    const paths = ALL_ADMIN_PAGES.map((page) => page.to);
    expect(new Set(ids).size).toBe(ids.length);
    expect(new Set(paths).size).toBe(paths.length);
    for (const path of paths) expect(path === '/admin' || path.startsWith('/admin/')).toBe(true);
  });

  it('gives every sidebar entry a real page and has no page without an entry (no placeholders)', () => {
    expect(Object.keys(ADMIN_PAGE_ELEMENTS).sort()).toEqual(ALL_ADMIN_PAGES.map((page) => page.id).sort());
  });

  it('lists only existing features, grouped into three categories', () => {
    expect(ADMIN_HOME.label).toBe('Dashboard');
    expect(ADMIN_NAV_GROUPS.map((group) => [group.label, group.items.map((item) => item.label)])).toEqual([
      ['User & Access Management', ['Organisations', 'Individual users', 'Login lockouts']],
      ['Knowledge & AI', ['BRIM', 'Documents & ingestion', 'Knowledge Intelligence', 'GitHub Knowledge Ingestion', 'Sources & repository', 'Retrieval sandbox']],
      ['Platform Management', ['System configuration', 'LLM resources & quotas', 'Token Optimizer']],
    ]);
  });

  it('finds the page for a path, ignoring a trailing slash', () => {
    expect(findAdminPage('/admin')?.id).toBe('dashboard');
    expect(findAdminPage('/admin/')?.id).toBe('dashboard');
    expect(findAdminPage('/admin/organisations/')?.id).toBe('organisations');
    expect(findAdminPage('/admin/unknown')).toBeNull();
    expect(findAdminPage('/app')).toBeNull();
  });

  it('knows which category holds each page, so that category can open automatically', () => {
    expect(groupForPath('/admin/organisations')).toBe('access');
    expect(groupForPath('/admin/lockouts')).toBe('access');
    expect(groupForPath('/admin/documents')).toBe('knowledge');
    expect(groupForPath('/admin/sandbox')).toBe('knowledge');
    expect(groupForPath('/admin/knowledge')).toBe('knowledge');
    expect(groupForPath('/admin/system')).toBe('platform');
    expect(groupForPath('/admin')).toBeNull();
    expect(groupForPath('/admin/unknown')).toBeNull();
  });

  it('keeps BRIM selected inside its folders, and only BRIM matches sub-paths', () => {
    expect(findAdminPage('/admin/brim')?.id).toBe('brim');
    expect(findAdminPage('/admin/brim/ci')?.id).toBe('brim');
    expect(findAdminPage('/admin/brim/cross_module/')?.id).toBe('brim');
    expect(findAdminPage('/admin/brimstone')).toBeNull();
    expect(findAdminPage('/admin/organisations/x')).toBeNull();
    expect(groupForPath('/admin/brim/fica')).toBe('knowledge');
  });

  it('keeps the account pages (profile, settings) inside the admin portal', () => {
    expect(ADMIN_ACCOUNT_LINKS).toEqual({ profile: '/admin/profile', settings: '/admin/settings' });
  });

  it('titles every admin page, including the account pages', () => {
    expect(adminPageTitle('/admin/settings')).toBe('Settings · Super Admin');
    expect(adminPageTitle('/admin/profile/')).toBe('Profile · Super Admin');
    expect(adminPageTitle('/admin/organisations')).toBe('Organisations · Super Admin');
    expect(adminPageTitle('/admin/brim/ci')).toBe('BRIM · Super Admin');
    expect(adminPageTitle('/admin/unknown')).toBe('Super Admin');
  });

  it('builds route paths relative to /admin', () => {
    expect(relativeAdminPath('/admin')).toBe('');
    expect(relativeAdminPath('/admin/organisations')).toBe('organisations');
  });
});
