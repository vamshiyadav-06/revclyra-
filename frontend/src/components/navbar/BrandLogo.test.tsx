import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { BrandLogo } from './BrandLogo';

const render = (node: React.ReactNode) => renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);

describe('BrandLogo', () => {
  it('leads to the landing page by default (public pages)', () => {
    expect(render(<BrandLogo />)).toContain('href="/"');
  });
  it('can lead somewhere else, so the signed-in app keeps the user in the app', () => {
    const html = render(<BrandLogo to="/app" />);
    expect(html).toContain('href="/app"');
    expect(html).not.toContain('href="/"');
  });
  it('uses one static mark with a wordmark in the full variant', () => {
    const full = render(<BrandLogo />);
    const compact = render(<BrandLogo compact />);
    for (const html of [full, compact]) {
      expect(html.match(/<img /g)).toHaveLength(1);
      expect(html).toContain('signature-rc.svg');
      expect(html).toContain('aria-label="RevClyra home"');
      expect(html).not.toContain('signature-rc-loader');
    }
    expect(full).toContain('>RevClyra</span>');
    expect(compact).not.toContain('product-brand-wordmark');
  });
});
