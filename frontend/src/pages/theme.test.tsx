/// <reference types="node" />
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: null, logout: vi.fn() }),
}));

const { SettingsPage } = await import('./SettingsPage');
const bootstrap = readFileSync(new URL('../../public/theme-init.js', import.meta.url), 'utf8');
const theme = readFileSync(new URL('../index.css', import.meta.url), 'utf8');

const block = (selector: string) => theme.match(new RegExp(`^${selector}\\{([^}]+)\\}`, 'm'))![1];
const palette = (selector: string) => Object.fromEntries(
  [...block(selector).matchAll(/--(color-[\w-]+):\s*(#[\da-f]{6})\b/gi)]
    .map(([, name, value]) => [name.replace(/^color-/, ''), value.toUpperCase()]),
);

function contrast(first: string, second: string) {
  const luminance = (hex: string) => {
    const rgb = hex.slice(1).match(/../g)!.map((channel) => parseInt(channel, 16) / 255);
    const [red, green, blue] = rgb.map((channel) =>
      channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4);
    return red * 0.2126 + green * 0.7152 + blue * 0.0722;
  };
  const [dark, light] = [luminance(first), luminance(second)].sort((a, b) => a - b);
  return (light + 0.05) / (dark + 0.05);
}

afterEach(() => vi.unstubAllGlobals());

describe('RevClyra official palette', () => {
  const light = palette(':root');
  const dark = palette('\\.dark');

  it('defines the official tokens at the application root', () => {
    expect(light).toMatchObject({
      primary: '#E8630A', 'primary-hover': '#CF5400', accent: '#E8630A',
      background: '#FAF7F2', surface: '#FFFDF9', 'surface-alt': '#F2E9E0', 'surface-strong': '#F7E7D9',
      text: '#171614', 'text-secondary': '#62564E', border: '#E5D9CF', 'border-strong': '#D7C7B8',
      success: '#1D7D4D', error: '#B63A2D', action: '#BC4B00', 'action-hover': '#A84000', 'on-action': '#FFFFFF',
      'success-soft': '#E6F1E8', 'error-soft': '#F9E9E5', warning: '#855517', 'warning-soft': '#F9EED8',
    });
    const root = block(':root');
    expect(root).toContain('--color-accent-soft:rgba(232,99,10,0.12)');
    expect(root).toContain('--color-overlay:rgba(23,22,20,0.55)');
    expect(root).toContain('--radius-card:16px');
    expect(root).toContain('--shadow-soft:none');
    expect(root).toMatch(/--font-sans:'Satoshi','Inter',/);
  });

  it('has no competing colour system: component aliases only point at official tokens', () => {
    const aliases = [...block(':root').matchAll(/--(?!color-|font-|radius-|shadow-)([\w-]+):([^;]+)/g)];
    expect(aliases.length).toBeGreaterThan(20);
    for (const [, name, value] of aliases) {
      expect(value, name).not.toMatch(/#[\da-f]{3,8}\b|rgba?\(/i);
    }
    expect(block('\\.dark')).not.toMatch(/--(?!color-)[\w-]+:/);
  });

  it('styles the body from the tokens', () => {
    expect(theme).toContain('body{margin:0;min-width:320px;background:var(--color-background);color:var(--color-text);font:400 16px/1.5 var(--font-sans)}');
  });

  it.each([['light', light], ['dark', dark]])('keeps body and secondary text readable on every surface (%s)', (_, colors) => {
    for (const surface of ['background', 'surface', 'surface-alt', 'surface-strong']) {
      expect(contrast(colors.text, colors[surface])).toBeGreaterThanOrEqual(4.5);
      expect(contrast(colors['text-secondary'], colors[surface])).toBeGreaterThanOrEqual(4.5);
      // Accent text on tints (badges, chips, sidebar) uses the darker action token.
      expect(contrast(colors['action-hover'], colors[surface])).toBeGreaterThanOrEqual(4.5);
    }
    expect(contrast(colors.action, colors.background)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(colors.action, colors.surface)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(colors.error, colors['error-soft'])).toBeGreaterThanOrEqual(4.5);
    expect(contrast(colors.warning, colors['warning-soft'])).toBeGreaterThanOrEqual(4.5);
    // The official success pair is 4.43:1 in light mode (just under AA for small text).
    expect(contrast(colors.success, colors['success-soft'])).toBeGreaterThanOrEqual(4.4);
  });

  it('colours the RevClyra wordmark with the logo navy, readable in both themes', () => {
    expect(light.wordmark).toBe('#282A7A');
    expect(theme).toMatch(/\n\.product-brand-wordmark\{color:var\(--color-wordmark\);/);
    for (const colors of [light, dark]) {
      for (const surface of [colors.background, colors.surface, colors['surface-alt']]) {
        expect(contrast(colors.wordmark, surface)).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  it('styles the shared buttons from the tokens: orange primary, surface-alt secondary', () => {
    const rule = (selector: string) => theme.match(new RegExp(`(?:^|\\n)${selector.replace('.', '\\.')}\\{([^}]*)\\}`))?.[1] ?? '';
    expect(rule('.button-brand')).toBe('background:var(--primary);color:var(--on-primary)');
    expect(rule('.button-dark')).toBe('background:var(--color-surface-alt);color:var(--color-text);border-color:var(--color-border)');
    expect(rule('.button-dark:hover')).toContain('background:var(--color-surface-strong)');
    expect(rule('.button-dark:hover')).toContain('border-color:var(--color-border-strong)');
  });

  it('marks the main action of the project form as the primary button', async () => {
    const { ProjectModal } = await import('../components/projects/ProjectModal');
    const html = renderToStaticMarkup(<ProjectModal onClose={() => {}} onSave={() => {}} />);
    expect(html).toMatch(/<button class="button button-brand button-small" type="submit"/);
    expect(html).toMatch(/<button class="button button-outline button-small" type="button"/);
  });

  it('keeps the orange primary visible as a control and its white label at least large-text contrast', () => {
    for (const colors of [light, dark]) {
      expect(contrast(colors.primary, colors.background)).toBeGreaterThanOrEqual(3);
      expect(contrast(colors['on-action'], colors.primary)).toBeGreaterThanOrEqual(3);
    }
    expect(contrast(light['on-action'], light.action)).toBeGreaterThanOrEqual(4.5);
  });
});

describe('theme before React renders', () => {
  it.each([
    [null, true, false],
    ['invalid', true, false],
    ['light', true, false],
    ['dark', false, true],
    ['system', true, true],
    ['system', false, false],
  ])('resolves preference %s with system dark=%s to dark=%s', (saved, systemDark, expectedDark) => {
    const classes = new Set(['dark']);
    runInNewContext(bootstrap, {
      localStorage: { getItem: (key: string) => key === 'clyptus-light-default-v1' ? 'applied' : saved },
      window: { matchMedia: () => ({ matches: systemDark }) },
      document: { documentElement: { classList: {
        add: (name: string) => classes.add(name),
        remove: (name: string) => classes.delete(name),
      } } },
    });
    expect(classes.has('dark')).toBe(expectedDark);
  });

  it.each(['dark', 'system', null])('switches legacy preference %s to light once', (saved) => {
    const storage = new Map<string, string>();
    if (saved) storage.set('clyptus-appearance', saved);
    const classes = new Set(['dark']);
    const context = {
      localStorage: {
        getItem: (key: string) => storage.get(key) ?? null,
        setItem: (key: string, value: string) => storage.set(key, value),
      },
      window: { matchMedia: () => ({ matches: true }) },
      document: { documentElement: { classList: {
        add: (name: string) => classes.add(name),
        remove: (name: string) => classes.delete(name),
      } } },
    };
    runInNewContext(bootstrap, context);
    expect(classes.has('dark')).toBe(false);
    expect(storage.get('clyptus-appearance')).toBe('light');
    storage.set('clyptus-appearance', 'dark');
    runInNewContext(bootstrap, context);
    expect(classes.has('dark')).toBe(true);
    expect(storage.get('clyptus-appearance')).toBe('dark');
  });

  it('falls back to light when browser storage is unavailable', () => {
    const remove = vi.fn();
    runInNewContext(bootstrap, {
      localStorage: { getItem: () => { throw new Error('Storage blocked'); } },
      document: { documentElement: { classList: { remove } } },
    });
    expect(remove).toHaveBeenCalledWith('dark');
  });

  it('starts the HTML shell in light mode before the bootstrap script runs', () => {
    const html = readFileSync(new URL('../../index.html', import.meta.url), 'utf8');
    expect(html).toContain('<html lang="en">');
    expect(html).toContain('name="theme-color" content="#FAF7F2"');
  });
});

describe('appearance settings', () => {
  it.each([
    [null, 'Light'],
    ['invalid', 'Light'],
    ['light', 'Light'],
    ['dark', 'Dark'],
    ['system', 'System'],
  ])('selects %s as %s', (saved, selected) => {
    vi.stubGlobal('localStorage', { getItem: () => saved });
    const html = renderToStaticMarkup(<MemoryRouter><SettingsPage /></MemoryRouter>);
    expect(html).toMatch(new RegExp(`class="appearance-option cursor-pointer selected"[^>]*>.*?<span>${selected}</span>`));
    expect(html.match(/appearance-option cursor-pointer selected/g)).toHaveLength(1);
  });
});
