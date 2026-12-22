/**
 * The running token count of the answer being generated, from the stream's `usage` events (the server's
 * metered figure: provider-reported tokens, with a character estimate only while a reply is still streaming)
 * and finally the done event's `token_usage.used`.
 *
 * A tiny external store rather than React state: `usage` events can arrive with every streamed chunk, and the
 * only thing that needs them is the counter under the loading animation, which subscribes and animates its own
 * text. The chat page and its message list therefore never re-render for a usage event.
 */
type Listener = (tokens: number) => void;

let current = 0;
const listeners = new Set<Listener>();

const publish = (tokens: number) => {
  const next = Number.isFinite(tokens) ? Math.max(0, Math.round(tokens)) : 0;
  if (next === current) return;
  current = next;
  listeners.forEach((listener) => listener(current));
};

/** How long the number takes to catch up with a new figure. Each update restarts the glide from the value on
 *  screen, so frequent updates read as one smooth climb instead of jumps. */
export const GLIDE_MS = 450;

export interface GlideScheduler {
  now: () => number;
  frame: (callback: (time: number) => void) => number;
  cancel: (handle: number) => void;
}

/** Animates a displayed count towards the latest target (ease-out), calling `paint` only when the whole number
 *  on screen changes, and landing exactly on the target. With `reduceMotion` it jumps straight to the target. */
export const createTokenGlide = (
  paint: (tokens: number) => void,
  scheduler: GlideScheduler,
  reduceMotion = false,
) => {
  let shown = 0;
  let from = 0;
  let target = 0;
  let startedAt = 0;
  let handle = 0;

  const step = (time: number) => {
    const progress = Math.min(1, Math.max(0, (time - startedAt) / GLIDE_MS));
    const next = Math.round(from + (target - from) * (1 - (1 - progress) ** 3));
    if (next !== shown) {
      shown = next;
      paint(shown);
    }
    handle = progress < 1 ? scheduler.frame(step) : 0;
  };

  return {
    to(tokens: number) {
      if (tokens === target) return;
      target = tokens;
      if (reduceMotion) {
        shown = target;
        paint(shown);
        return;
      }
      from = shown;
      startedAt = scheduler.now();
      if (!handle) handle = scheduler.frame(step);
    },
    shown: () => shown,
    stop() {
      if (handle) scheduler.cancel(handle);
      handle = 0;
    },
  };
};

export const liveTokens = {
  get: (): number => current,
  /** The latest figure for the active answer (it can be corrected downwards when the real count arrives). */
  set: publish,
  /** A new answer starts counting from zero. */
  reset: () => publish(0),
  subscribe(listener: Listener): () => void {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  },
};
