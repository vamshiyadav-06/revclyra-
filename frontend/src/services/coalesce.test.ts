import { describe, expect, it, vi } from 'vitest';
import { coalesceSameTurn } from './coalesce';

describe('coalesceSameTurn', () => {
  it('sends one request for callers in the same turn and gives them the same result', async () => {
    const load = vi.fn(() => Promise.resolve(['org']));
    const shared = coalesceSameTurn(load);
    const [first, second] = await Promise.all([shared(), shared()]);
    expect(load).toHaveBeenCalledTimes(1);
    expect(first).toBe(second);
  });

  it('starts a fresh request in a later turn, even while the earlier one is still pending', async () => {
    let resolveFirst: (value: string) => void = () => undefined;
    const load = vi
      .fn<() => Promise<string>>()
      .mockImplementationOnce(() => new Promise((resolve) => { resolveFirst = resolve; }))
      .mockImplementationOnce(() => Promise.resolve('after the change'));
    const shared = coalesceSameTurn(load);

    const before = shared();
    await Promise.resolve(); // next turn: e.g. a reload triggered after an approval
    const after = shared();
    resolveFirst('before the change');

    await expect(after).resolves.toBe('after the change');
    await expect(before).resolves.toBe('before the change');
    expect(load).toHaveBeenCalledTimes(2);
  });

  it('shares a failure with every caller of that turn and retries on the next call', async () => {
    const load = vi.fn<() => Promise<string>>().mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce('ok');
    const shared = coalesceSameTurn(load);
    const results = await Promise.allSettled([shared(), shared()]);
    expect(results.map((r) => r.status)).toEqual(['rejected', 'rejected']);
    await expect(shared()).resolves.toBe('ok');
    expect(load).toHaveBeenCalledTimes(2);
  });
});
