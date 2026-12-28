import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import { ChatInput } from './ChatInput';

const render = (isLoading: boolean) =>
  renderToStaticMarkup(
    <ChatInput onSendMessage={vi.fn()} onStop={vi.fn()} isLoading={isLoading} mode="scholar" onModeChange={vi.fn()} />
  );

const tag = (html: string, name: string) => html.match(new RegExp(`<${name}[^>]*>`))?.[0] ?? '';
// The HTML attribute, not Tailwind's `disabled:` variant classes.
const isDisabled = (element: string) => / disabled(=|>|\s)/.test(element);

describe('ChatInput while an answer is being generated', () => {
  it('keeps the text box and the + button usable so the next question can be typed', () => {
    const html = render(true);
    const textarea = tag(html, 'textarea');
    const plus = html.match(/<button[^>]*title="Add files, folders or links"[^>]*>/)?.[0] ?? '';
    expect(textarea).not.toBe('');
    expect(plus).not.toBe('');
    expect(isDisabled(textarea)).toBe(false);
    expect(isDisabled(plus)).toBe(false);
  });

  it('still offers Stop instead of Send, so a second question cannot be submitted mid-answer', () => {
    const html = render(true);
    expect(html).toContain('title="Stop generating"');
    expect(html).not.toContain('title="Send message"');
  });

  it('shows Send when idle', () => {
    expect(render(false)).toContain('title="Send message"');
  });
});

describe('ChatInput copy', () => {
  it('asks plainly for the question and states the SAP BRIM-only scope underneath', () => {
    const html = render(false);
    expect(tag(html, 'textarea')).toContain('placeholder="Ask RevClyra"');
    expect(html).toContain('SAP BRIM answers only');
    expect(html).not.toContain('to add files, folders or links (or drop them here');
    expect(html).not.toMatch(/100\s*%/);
  });
});

describe('ChatInput toolbar', () => {
  it('puts High on the right beside the voice and send buttons, like ChatGPT\'s Think button', () => {
    const html = render(false);
    const plus = html.indexOf('title="Add files, folders or links"');
    const high = html.indexOf('aria-label="High mode"');
    const send = html.indexOf('title="Send message"');
    expect(plus).toBeGreaterThan(-1);
    expect(high).toBeGreaterThan(plus);
    expect(send).toBeGreaterThan(high);
    // The right-hand group opens after the + menu closes; High is its first button.
    const rightGroup = html.slice(html.lastIndexOf('<div class="flex shrink-0 items-center gap-1"', high), send);
    expect(rightGroup).toContain('aria-label="High mode"');
  });

  it('draws + and the voice button as borderless round icons and Send as a round orange button', () => {
    const html = render(false);
    const plus = html.match(/<button[^>]*title="Add files, folders or links"[^>]*>/)![0];
    const send = html.match(/<button[^>]*title="Send message"[^>]*>/)![0];
    expect(plus).toContain('rounded-full');
    // No resting fill or ring (hover: and active fills are fine).
    expect(plus).not.toMatch(/[\s"]bg-hover[\s"]|ring-2/);
    expect(send).toContain('rounded-full');
    expect(send).toContain('bg-primary');
  });
});

describe('ChatInput single-line bar', () => {
  it('puts +, the text box, High, voice and Send in one row, like ChatGPT', () => {
    const html = render(false);
    const row = html.match(/<div class="composer-row [^"]*">/)?.[0] ?? '';
    expect(row).toContain('flex');
    expect(row).toContain('items-end');
    const start = html.indexOf(row);
    const plus = html.indexOf('title="Add files, folders or links"');
    const text = html.indexOf('<textarea');
    const high = html.indexOf('aria-label="High mode"');
    const send = html.indexOf('title="Send message"');
    expect(start).toBeGreaterThan(-1);
    expect([start < plus, plus < text, text < high, high < send]).toEqual([true, true, true, true]);
    // No toolbar floating under the text any more.
    expect(html).not.toContain('absolute bottom-2.5');
    expect(tag(html, 'textarea')).not.toContain('pb-12');
  });

  it('is a fully rounded bar while it holds one line', () => {
    const form = tag(render(false), 'form');
    expect(form).toContain('rounded-[28px]');
    expect(form).not.toContain('rounded-2xl');
  });
});
