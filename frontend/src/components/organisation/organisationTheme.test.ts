/// <reference types="node" />
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const css = readFileSync(new URL('./organisation.css', import.meta.url), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].flatMap(([, selectors, declarations]) =>
  selectors.split(',').map((selector) => ({ selector: selector.trim(), declarations })),
);

describe('organisation sign-in background', () => {
  it('has no grey dot texture behind the sign-in pages', () => {
    const backgrounds = rules.filter(({ selector }) => selector.includes('.auth-split-org'));
    for (const { declarations } of backgrounds) expect(declarations).not.toMatch(/radial-gradient\(1px/);
  });
});

describe('admin Accounts panel theme', () => {
  it('keeps console-specific dark palette overrides behind the dark theme selector', () => {
    const palettes = rules.filter(({ selector, declarations }) => selector.includes('.org-console') && /--surface\s*:/.test(declarations));
    expect(palettes.length).toBeGreaterThan(0);
    for (const { selector } of palettes) expect(selector).toMatch(/^\.dark /);
    expect(rules.find(({ selector }) => selector === '.org-console')?.declarations).toContain('color:var(--text)');
  });

  it('scopes console-specific status and form colours to dark mode too', () => {
    const overrides = rules.filter(({ selector }) => /\.org-console\s+\.org-/.test(selector));
    expect(overrides.length).toBeGreaterThan(0);
    for (const { selector } of overrides) expect(selector).toMatch(/^\.dark /);
  });

  it('uses the inherited light/dark tokens for panel, table header and search field surfaces', () => {
    for (const selector of ['.org-panel', '.org-table th', '.org-search input']) {
      const declarations = rules.find((rule) => rule.selector === selector)?.declarations;
      expect(declarations).toMatch(/background:var\(--(?:surface|raised)\)/);
    }
  });
});

describe('Knowledge & AI sidebar theme', () => {
  it('uses the shared grey hover fill across submenus and removes the Hub highlight when a topic is selected', () => {
    const consoleCss = readFileSync(new URL('../../pages/organisation/org-console.css', import.meta.url), 'utf8');
    expect(consoleCss).toMatch(/\.org-console-hub-link\[data-topic-selected\]:not\(:hover\)\s*\{\s*background:\s*transparent;/);
    expect(consoleCss).toMatch(/\.org-console-subnav \.adm-nav-link:hover,\s*\.org-console-hub-link:hover\s*\{\s*background:\s*var\(--adm-sidebar-hover\);/);
  });

  it('uses icon colour alone for selected parents', () => {
    const consoleCss = readFileSync(new URL('../../pages/organisation/org-console.css', import.meta.url), 'utf8');
    expect(consoleCss).not.toMatch(/--adm-sidebar-active\s*:/);
    expect(consoleCss).toMatch(/\.org-console-parent-row\[data-parent-selected="true"\] \.adm-nav-icon\s*\{\s*color:\s*var\(--orange\);\s*\}/);
    expect(consoleCss).not.toMatch(/\.org-console-parent-row[^{}]*\{[^{}]*background:/);
  });

  it('shares the selected disclosure styles with the current topic and retains grey count badges', () => {
    const consoleCss = readFileSync(new URL('../../pages/organisation/org-console.css', import.meta.url), 'utf8');
    expect(consoleCss).toMatch(/\.org-console-disclosure\[data-active="true"\]\s*\{\s*background:\s*var\(--adm-sidebar-active\);/);
    expect(consoleCss).toMatch(/\.org-console-disclosure\[data-active="true"\] \.adm-nav-icon\s*\{\s*color:\s*var\(--orange\);/);
    expect(consoleCss).toMatch(/\.org-console-knowledge-list \.adm-nav-chevron\s*\{\s*color:\s*var\(--adm-sidebar-text\);/);
    expect(consoleCss).toMatch(/\.org-console-knowledge-list \.org-topic-count\s*\{\s*background:\s*var\(--adm-sidebar-hover\);\s*color:\s*var\(--adm-sidebar-text\);/);
  });
});
