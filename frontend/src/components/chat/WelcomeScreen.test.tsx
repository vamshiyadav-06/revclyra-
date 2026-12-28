import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { WelcomeScreen } from './WelcomeScreen';
import { DEFAULT_CHAT_MODE, nextChatMode } from '../../types';
import { ModeToggle } from './ModeToggle';

const render = () => renderToStaticMarkup(<WelcomeScreen />);

describe('WelcomeScreen', () => {
  it('keeps only the welcome, what to ask about and the safety note', () => {
    const html = render();
    expect(html).toContain('Welcome to RevClyra');
    expect(html).toContain('Ask about SAP and SAP BRIM: configuration, transactions, processes and troubleshooting.');
    expect(html).toContain('AI answers can contain mistakes. Test configuration changes in a non-production system first.');
    expect(html).not.toContain('Ask any question');
  });

  it('leaves out the eyebrow, mode description, suggestion cards and attachment hint', () => {
    const html = render();
    expect(html).not.toContain('SAP BRIM knowledge assistant');
    expect(html).not.toContain('aria-label="High mode"');
    expect(html).not.toMatch(/Try a (quick|research) question/);
    expect(html).not.toContain('<button');
    expect(html).not.toContain('You can attach');
  });

  it('defaults to the RAG Pipeline and toggles between the existing routes', () => {
    expect(DEFAULT_CHAT_MODE).toBe('scholar');
    expect(nextChatMode(DEFAULT_CHAT_MODE)).toBe('sprint');
    expect(nextChatMode('sprint')).toBe('scholar');
  });

  it('uses Signature orange on the lightning icon of the composer High control in both modes', () => {
    for (const mode of ['scholar', 'sprint'] as const) {
      const composer = renderToStaticMarkup(<ModeToggle mode={mode} onModeChange={() => {}} />);
      expect(composer).toMatch(/<svg[^>]*class="[^"]*lucide-zap text-orange-500 h-4 w-4"/);
    }
  });

  it('looks like ChatGPT\'s Think button: a borderless pill, icon before the label, tinted when on', () => {
    const off = renderToStaticMarkup(<ModeToggle mode="scholar" onModeChange={() => {}} />);
    const on = renderToStaticMarkup(<ModeToggle mode="sprint" onModeChange={() => {}} />);
    for (const html of [off, on]) {
      const classes = html.match(/<button[^>]*class="([^"]*)"/)![1].split(/\s+/);
      expect(classes).toEqual(expect.arrayContaining(['rounded-full', 'h-8']));
      expect(html).not.toMatch(/<button[^>]*class="[^"]*\bborder\b/);
      expect(html).toMatch(/<\/svg><span class="text-\[13px\] font-medium leading-none">High<\/span><\/button>/);
    }
    expect(off).toContain('aria-pressed="false"');
    expect(off).toContain('text-secondary');
    expect(off).not.toContain('bg-accent-soft');
    expect(on).toContain('aria-pressed="true"');
    expect(on).toMatch(/bg-accent-soft[^"]*text-accent-text|text-accent-text[^"]*bg-accent-soft/);
  });
});
