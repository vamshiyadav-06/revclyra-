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

const palette = (selector: string) => Object.fromEntries(
  [...theme.match(new RegExp(`^${selector}\\{([^}]+)\\}`, 'm'))![1].matchAll(/--([\w-]+):\s*(#[\da-f]{6})\b/gi)]
    .map(([, name, value]) => [name, value.toUpperCase()]),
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

describe('RevClyra Signature palette', () => {
  const light = palette(':root');
  const dark = palette('\\.dark');

  it('sets the approved semantic colours at the application root', () => {
    expect(light).toMatchObject({
      'brand-teal': '#073B3D', orange: '#FF6439', mint: '#A1CCB8',
      paper: '#FFFFFF', surface: '#FFFFFF', input: '#FFFFFF', sidebar: '#EFF5F1',
      raised: '#E5EEE9', selected: '#DCEBE3', ink: '#183536', muted: '#647875',
      line: '#DCE7E3', 'user-message': '#E7F0ED',
    });
    expect(dark).toMatchObject({
      paper: '#102123', surface: '#183638', sidebar: '#0B3032', raised: '#214244',
      selected: '#285153', ink: '#EAF4EF', muted: '#A5BCB7', line: '#2D4C4D',
    });
  });

  it.each([light, dark])('keeps readable text on the canvas, cards and interaction fills', (colors) => {
    for (const background of ['paper', 'surface']) {
      expect(contrast(colors.ink, colors[background])).toBeGreaterThanOrEqual(4.5);
      expect(contrast(colors.muted, colors[background])).toBeGreaterThanOrEqual(4.5);
    }
    for (const background of ['sidebar', 'raised', 'selected']) {
      expect(contrast(colors['muted-on-tint'], colors[background])).toBeGreaterThanOrEqual(4.5);
      expect(contrast(colors['orange-text'], colors[background])).toBeGreaterThanOrEqual(4.5);
    }
  });

  it('uses a dark foreground on the orange Send button and contrasting primary actions', () => {
    expect(contrast(light.orange, light['on-orange'])).toBeGreaterThanOrEqual(4.5);
    expect(contrast(light['brand-teal'], light['on-primary'])).toBeGreaterThanOrEqual(4.5);
    expect(contrast(light.mint, light['brand-teal'])).toBeGreaterThanOrEqual(4.5);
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
    expect(html).toContain('name="theme-color" content="#ffffff"');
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
