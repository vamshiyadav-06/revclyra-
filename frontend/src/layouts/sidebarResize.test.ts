import { describe, expect, it } from 'vitest';
import {
  DEFAULT_SIDEBAR_WIDTH,
  MAX_SIDEBAR_WIDTH,
  MIN_SIDEBAR_WIDTH,
  clampSidebarWidth,
  storedSidebarWidth,
} from './sidebarResize';

describe('sidebar resizing', () => {
  it('keeps pointer and keyboard widths inside the supported range', () => {
    expect(clampSidebarWidth(MIN_SIDEBAR_WIDTH - 100)).toBe(MIN_SIDEBAR_WIDTH);
    expect(clampSidebarWidth(317.6)).toBe(318);
    expect(clampSidebarWidth(MAX_SIDEBAR_WIDTH + 100)).toBe(MAX_SIDEBAR_WIDTH);
  });

  it('uses the default for missing or invalid saved values and clamps old values', () => {
    expect(storedSidebarWidth(null)).toBe(DEFAULT_SIDEBAR_WIDTH);
    expect(storedSidebarWidth('not-a-number')).toBe(DEFAULT_SIDEBAR_WIDTH);
    expect(storedSidebarWidth('100')).toBe(MIN_SIDEBAR_WIDTH);
    expect(storedSidebarWidth('900')).toBe(MAX_SIDEBAR_WIDTH);
    expect(storedSidebarWidth('304')).toBe(304);
  });
});
