import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { chatLayout } from './chatLayout';

describe('chat layout before and after the first question', () => {
  it('splits the free space evenly above and below the chat box on wider screens while the chat is empty', () => {
    const empty = chatLayout(true);
    // Messages area above and spacer below both grow equally, so the chat box lands in the vertical middle.
    expect(empty.scroller).toMatch(/(^|\s)flex-1(\s|$)/);
    expect(empty.spacer).toContain('md:flex-1');
    expect(empty.spacer).toContain('md:block');
    // The welcome sits directly above the chat box and is never squeezed below its own height.
    expect(empty.welcome).toContain('md:items-end');
    expect(empty.scroller).toContain('md:min-h-fit');
  });

  it('keeps the chat box at the bottom on phones, as in ChatGPT', () => {
    const empty = chatLayout(true);
    expect(empty.spacer).toMatch(/(^|\s)hidden(\s|$)/);
    expect(empty.welcome).toMatch(/(^|\s)items-center(\s|$)/);
  });

  it('puts the chat box back at the bottom once there are messages', () => {
    const chat = chatLayout(false);
    expect(chat.spacer).toBe('hidden');
    expect(chat.scroller).toMatch(/(^|\s)flex-1(\s|$)/);
    expect(chat.scroller).not.toContain('min-h-fit');
  });

  it('is wired into the chat page without moving the chat box in the component tree', () => {
    const page = readFileSync(new URL('./ChatPage.tsx', import.meta.url), 'utf-8');
    expect(page).toContain("import { chatLayout } from './chatLayout';");
    expect(page).toContain('const layout = chatLayout(isEmptyChat);');
    // One ChatInput, rendered unconditionally, so it keeps focus and its state when the first question is sent.
    expect(page.match(/<ChatInput\b/g)).toHaveLength(1);
    expect(page).not.toMatch(/isEmptyChat\s*\?\s*\(?\s*<ChatInput/);
    // The spacer comes right after the chat box.
    expect(page).toMatch(/<ChatInput[\s\S]*?\/>\s*<div aria-hidden="true" className=\{layout\.spacer\} \/>/);
  });
});
