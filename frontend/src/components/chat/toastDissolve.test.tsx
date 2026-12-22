import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { SavedToastPill } from './TokenSavedToast';
import { DISSOLVE_MS, DUST, VISIBLE_MS, WIPE_MS, scheduleDissolve } from './toastDissolve';

const css = readFileSync(new URL('../../index.css', import.meta.url), 'utf8');
const pill = (leaving: boolean) =>
  renderToStaticMarkup(<SavedToastPill text="You saved ~3,100 tokens" detail="d" leaving={leaving} onClose={() => {}} />);

describe('scheduleDissolve', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  it('turns the pop-up to dust when its time is up and removes it once the dust is gone', () => {
    const leave = vi.fn();
    const close = vi.fn();
    scheduleDissolve(leave, close, false);

    vi.advanceTimersByTime(VISIBLE_MS - 1);
    expect(leave).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(leave).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(DISSOLVE_MS - 1);
    expect(close).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(close).toHaveBeenCalledTimes(1);
  });

  it('just closes for people who asked for reduced motion', () => {
    const leave = vi.fn();
    const close = vi.fn();
    scheduleDissolve(leave, close, true);

    vi.advanceTimersByTime(VISIBLE_MS);
    expect(leave).not.toHaveBeenCalled();
    expect(close).toHaveBeenCalledTimes(1);
  });

  it.each([0, VISIBLE_MS + 10])('does nothing more once cancelled after %i ms', (elapsed) => {
    const close = vi.fn();
    const cancel = scheduleDissolve(() => {}, close, false);
    vi.advanceTimersByTime(elapsed);
    cancel();
    vi.advanceTimersByTime(60_000);
    expect(close).not.toHaveBeenCalled();
  });
});

describe('the dust', () => {
  it('only exists while the pop-up leaves, and screen readers skip it', () => {
    expect(pill(false)).not.toContain('toast-dust');
    const html = pill(true);
    expect(html.match(/class="toast-dust"/g)).toHaveLength(DUST.length);
    expect(html).toContain('toast-dissolve');
    expect(html).toMatch(/<div aria-hidden="true"[^>]*><i class="toast-dust"/);
  });

  it('follows the wipe from left to right and is gone before the pop-up is removed', () => {
    const byPlace = [...DUST].sort((a, b) => a.left - b.left);
    expect(byPlace.map((d) => d.delay)).toEqual([...byPlace.map((d) => d.delay)].sort((a, b) => a - b));
    for (const speck of DUST) {
      expect(speck.delay).toBeLessThanOrEqual(WIPE_MS);
      expect(speck.delay + speck.life).toBeLessThanOrEqual(DISSOLVE_MS);
    }
  });

  it('has its animations in the stylesheet', () => {
    expect(css).toContain('@keyframes toast-wipe');
    expect(css).toContain('@keyframes toast-dust');
  });
});
