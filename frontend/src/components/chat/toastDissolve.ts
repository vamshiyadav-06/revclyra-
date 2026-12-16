/** How the "You saved" pop-up leaves: it is wiped away from left to right while specks of dust drift off. */

export const VISIBLE_MS = 6000;
/** The wipe across the pop-up (the toast-wipe animation in index.css). */
export const WIPE_MS = 650;
const DUST_LIFE_MS = 650;
/** From the first speck to the last one fading out. */
export const DISSOLVE_MS = WIPE_MS + DUST_LIFE_MS;

export interface Speck {
  /** Where it starts, in percent of the pop-up. */
  left: number;
  top: number;
  size: number;
  /** How far it drifts, in pixels. */
  dx: number;
  dy: number;
  delay: number;
  life: number;
}

/** A fixed, repeatable scatter in 0..1, so a re-render never moves the dust. */
const scatter = (n: number) => {
  const value = Math.sin(n * 12.9898) * 43758.5453;
  return value - Math.floor(value);
};

const SPECKS = 120;

export const DUST: Speck[] = Array.from({ length: SPECKS }, (_, i) => {
  const place = (i + 0.5) / SPECKS;
  return {
    left: Math.round(place * 1000) / 10,
    top: Math.round(10 + scatter(i + 1) * 80),
    size: 2 + Math.round(scatter(i + 101) * 2),
    dx: Math.round(10 + scatter(i + 201) * 34),
    dy: -Math.round(8 + scatter(i + 301) * 34),
    delay: Math.round(place * WIPE_MS),
    life: Math.round(DUST_LIFE_MS * (0.7 + scatter(i + 401) * 0.3)),
  };
});

/** Starts the pop-up's clock: `onLeave` when its time is up, `onClose` when the dust is gone. With reduced motion
 *  it only closes. Returns the cancel function. */
export function scheduleDissolve(onLeave: () => void, onClose: () => void, reduceMotion: boolean): () => void {
  let timer = setTimeout(() => {
    if (reduceMotion) {
      onClose();
      return;
    }
    onLeave();
    timer = setTimeout(onClose, DISSOLVE_MS);
  }, VISIBLE_MS);
  return () => clearTimeout(timer);
}
