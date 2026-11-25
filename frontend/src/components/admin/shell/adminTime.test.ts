import { describe, expect, it } from 'vitest';
import { asUtcTimestamp } from './adminTime';

describe('asUtcTimestamp', () => {
  it('marks offset-less server timestamps as UTC', () => {
    expect(asUtcTimestamp('2026-11-24T08:00:00')).toBe('2026-11-24T08:00:00Z');
    expect(asUtcTimestamp('2026-11-24T08:00:00.123456')).toBe('2026-11-24T08:00:00.123456Z');
    expect(new Date(asUtcTimestamp('2026-11-24T08:00:00')!).toISOString()).toBe('2026-11-24T08:00:00.000Z');
  });

  it('leaves timestamps that already carry a zone alone', () => {
    expect(asUtcTimestamp('2026-11-24T08:00:00Z')).toBe('2026-11-24T08:00:00Z');
    expect(asUtcTimestamp('2026-11-24T08:00:00+00:00')).toBe('2026-11-24T08:00:00+00:00');
    expect(asUtcTimestamp('2026-11-24T13:30:00+0530')).toBe('2026-11-24T13:30:00+0530');
  });

  it('passes missing values through', () => {
    expect(asUtcTimestamp(null)).toBeNull();
    expect(asUtcTimestamp(undefined)).toBeNull();
    expect(asUtcTimestamp('')).toBeNull();
  });
});
