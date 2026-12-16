import { afterEach, describe, expect, it } from 'vitest';
import { GLIDE_MS, createTokenGlide, liveTokens } from './liveTokens';

/** A manual clock and frame queue standing in for performance.now / requestAnimationFrame. */
const fakeFrames = () => {
  let time = 0;
  let queued: Array<(t: number) => void> = [];
  return {
    scheduler: {
      now: () => time,
      frame: (callback: (t: number) => void) => {
        queued.push(callback);
        return queued.length;
      },
      cancel: () => {
        queued = [];
      },
    },
    advance(ms: number) {
      time += ms;
      const run = queued;
      queued = [];
      run.forEach((callback) => callback(time));
    },
    pending: () => queued.length,
  };
};

const settle = (frames: ReturnType<typeof fakeFrames>) => {
  for (let i = 0; i < 100 && frames.pending(); i += 1) frames.advance(16);
};

afterEach(() => liveTokens.reset());

describe('liveTokens', () => {
  it('starts each answer at zero and notifies subscribers only on a change', () => {
    const seen: number[] = [];
    const unsubscribe = liveTokens.subscribe((tokens) => seen.push(tokens));
    liveTokens.set(120.4);
    liveTokens.set(120);
    liveTokens.set(-5);
    liveTokens.set(Number.NaN);
    liveTokens.set(2086);
    liveTokens.reset();
    unsubscribe();
    liveTokens.set(9);
    expect(seen).toEqual([120, 0, 2086, 0]);
  });
});

describe('createTokenGlide', () => {
  it('climbs smoothly from zero and lands exactly on the target', () => {
    const frames = fakeFrames();
    const painted: number[] = [];
    const glide = createTokenGlide((tokens) => painted.push(tokens), frames.scheduler);

    glide.to(286);
    settle(frames);

    expect(painted[0]).toBeGreaterThan(0);
    expect(painted).toEqual([...painted].sort((a, b) => a - b));
    expect(painted.at(-1)).toBe(286);
    expect(new Set(painted).size).toBe(painted.length); // paints only when the number changes
    expect(frames.pending()).toBe(0); // no frames once settled
  });

  it('follows a moving target without restarting from zero, then reconciles down to the final count', () => {
    const frames = fakeFrames();
    const painted: number[] = [];
    const glide = createTokenGlide((tokens) => painted.push(tokens), frames.scheduler);

    glide.to(1000);
    frames.advance(GLIDE_MS / 3);
    const midway = glide.shown();
    expect(midway).toBeGreaterThan(0);
    expect(midway).toBeLessThan(1000);

    glide.to(2200); // more streamed text
    frames.advance(16);
    expect(glide.shown()).toBeGreaterThanOrEqual(midway);
    settle(frames);
    expect(glide.shown()).toBe(2200);

    glide.to(2086); // the provider's count arrives and is lower than the estimate
    settle(frames);
    expect(painted.at(-1)).toBe(2086);
  });

  it('jumps straight to the figure when motion is reduced', () => {
    const frames = fakeFrames();
    const painted: number[] = [];
    const glide = createTokenGlide((tokens) => painted.push(tokens), frames.scheduler, true);
    glide.to(512);
    expect(painted).toEqual([512]);
    expect(frames.pending()).toBe(0);
  });

  it('stops scheduling frames when stopped', () => {
    const frames = fakeFrames();
    const glide = createTokenGlide(() => {}, frames.scheduler);
    glide.to(900);
    glide.stop();
    expect(frames.pending()).toBe(0);
  });
});
