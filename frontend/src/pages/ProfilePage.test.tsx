import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { User } from '../types';
import { ProfilePage } from './ProfilePage';

const auth = vi.hoisted(() => ({ user: null as User | null }));
vi.mock('../context/AuthContext', () => ({ useAuth: () => auth }));

const render = (user: User | null) => {
  auth.user = user;
  return renderToStaticMarkup(<ProfilePage />);
};

describe('Profile page', () => {
  it('groups the identity, personal fields and security details in one read-only panel', () => {
    const html = render({ id: 'fixture', name: 'Asha Rao', email: 'asha@example.test', dateOfBirth: '1990-01-02' });
    expect(html).toMatch(/<h1><svg[^>]*profile-heading-icon[^>]*aria-hidden="true"[^>]*>.*?<\/svg> Profile<\/h1>/);
    expect(html.match(/class="profile-section-icon" aria-hidden="true"/g)).toHaveLength(2);
    expect(html).toMatch(/<div class="profile-panel"><div class="profile-identity">.*?Connected enterprise profile/);
    expect(html).toMatch(/Personal Information<\/h2><dl class="profile-details">/);
    expect(html).toMatch(/Account Security<\/h2><dl class="profile-security"><dt>Security Model<\/dt>/);
    expect(html).toContain('class="profile-identity-avatar" aria-hidden="true">A</span>');
    expect(html).toContain('<dd>Asha Rao</dd>');
    expect(html).toContain('<dd>asha@example.test</dd>');
    expect(html).toContain('<dd>1990-01-02</dd>');
    expect(html).toContain('<dd>JWT Enterprise Isolation</dd>');
    expect(html).not.toMatch(/Profile Overview|YOUR SPACE, YOURS ALONE|<button|<input|<a\s/);
  });

  it('uses the existing avatar when supplied and leaves the optional birth date out', () => {
    const html = render({ id: 'fixture', name: 'Sam', email: 'sam@example.test', avatar: '/avatar.png' });
    expect(html).toContain('<img src="/avatar.png" alt=""/>');
    expect(html).not.toContain('Date of birth');
  });
});
