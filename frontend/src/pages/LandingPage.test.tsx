import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: null }),
}));

const { LandingPage } = await import('./LandingPage');

const render = () =>
  renderToStaticMarkup(
    <MemoryRouter initialEntries={['/']}>
      <LandingPage />
    </MemoryRouter>,
  );

describe('LandingPage', () => {
  it('identifies the approved developer without the legacy company name', () => {
    const page = render();
    expect(page).toContain('Clyptus Software Solutions');
    expect(page).not.toContain('Clyptus Technologies');
  });
  it('shows the "What is RevClyra" label without a section number', () => {
    const label = render().match(/<div class="intro-label">([\s\S]*?)<\/div>/)?.[1] ?? '';

    expect(label).toContain('WHAT IS RevClyra');
    expect(label).not.toContain('section-index');
    expect(label).not.toMatch(/>\s*01\s*</);
  });
});
