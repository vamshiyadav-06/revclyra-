import { describe, expect, it, vi } from 'vitest';
import { _test, itemsFromFileList, planUploadBatches, uploadInBatches, type UploadItem } from './uploadBatches';

const limits = {
  max_file_bytes: 1000,
  max_request_bytes: 2500,
  max_files_per_request: 3,
  allowed_extensions: ['.pdf', '.txt', '.md'],
};

const item = (relativePath: string, size: number): UploadItem => {
  const name = relativePath.split('/').pop()!;
  return { file: new File([new Uint8Array(size)], name), relativePath };
};

describe('planUploadBatches', () => {
  it('splits by file count and by request size, keeping order', () => {
    const items = [
      item('A/1.pdf', 900), item('A/2.pdf', 900), item('A/B/3.txt', 900),
      item('4.md', 100), item('5.md', 100), item('6.md', 100), item('7.md', 100),
    ];
    const plan = planUploadBatches(items, limits);
    expect(plan.batches.map((b) => b.map((i) => i.relativePath))).toEqual([
      ['A/1.pdf', 'A/2.pdf'], // a third 900-byte file would pass 2500 bytes
      ['A/B/3.txt', '4.md', '5.md'], // three files per request
      ['6.md', '7.md'],
    ]);
  });

  it('sets aside unsupported, oversized, empty and hidden files instead of sending them', () => {
    const plan = planUploadBatches(
      [item('ok.pdf', 10), item('movie.mp4', 10), item('huge.pdf', 5000), item('empty.txt', 0),
        item('Folder/.DS_Store', 10), item('__MACOSX/x.pdf', 10)],
      limits,
    );
    expect(plan.batches.flat().map((i) => i.relativePath)).toEqual(['ok.pdf']);
    expect(plan.unsupported.map((i) => i.relativePath)).toEqual(['movie.mp4']);
    expect(plan.tooLarge.map((i) => i.relativePath)).toEqual(['huge.pdf', 'empty.txt']);
    expect(plan.hidden).toHaveLength(2);
  });
});

describe('uploadInBatches', () => {
  it('sends every batch in turn with relative paths and totals the results', async () => {
    const plan = planUploadBatches([item('A/1.pdf', 10), item('A/2.pdf', 10), item('A/3.pdf', 10), item('B/4.pdf', 10)], limits);
    const calls: string[][] = [];
    const upload = vi.fn(async (_files: File[], paths: string[]) => {
      calls.push(paths);
      return { registered_count: paths.length - 1, duplicate_count: 1, errors: [] };
    });
    const progress: number[] = [];
    const summary = await uploadInBatches(plan, upload, (p) => progress.push(p.filesSent));

    expect(calls).toEqual([['A/1.pdf', 'A/2.pdf', 'A/3.pdf'], ['B/4.pdf']]);
    expect(summary).toMatchObject({ registered: 2, duplicates: 2, failed: [], batchesDone: 2, batchesTotal: 2 });
    expect(progress).toEqual([0, 3, 4]);
  });

  it('retries a failed batch once and keeps going when it still fails', async () => {
    const plan = planUploadBatches([item('1.pdf', 10), item('2.pdf', 10), item('3.pdf', 10), item('4.pdf', 10)], limits);
    let call = 0;
    const upload = vi.fn(async (_files: File[], paths: string[]) => {
      call += 1;
      if (call <= 2) throw new Error('Network error');
      return { registered_count: paths.length, errors: [] };
    });
    const summary = await uploadInBatches(plan, upload);
    expect(upload).toHaveBeenCalledTimes(3);
    expect(summary.registered).toBe(1);
    expect(summary.failed.map((f) => f.name)).toEqual(['1.pdf', '2.pdf', '3.pdf']);
  });

  it('stops between batches when asked to', async () => {
    const plan = planUploadBatches([item('1.pdf', 10), item('2.pdf', 10), item('3.pdf', 10), item('4.pdf', 10)], limits);
    let stop = false;
    const upload = vi.fn(async (_files: File[], paths: string[]) => {
      stop = true;
      return { registered_count: paths.length };
    });
    const summary = await uploadInBatches(plan, upload, undefined, () => stop);
    expect(upload).toHaveBeenCalledTimes(1);
    expect(summary.batchesDone).toBe(1);
  });
});

describe('folder selection', () => {
  it('keeps the webkitRelativePath of picked folders', () => {
    const file = new File(['x'], 'guide.pdf');
    Object.defineProperty(file, 'webkitRelativePath', { value: 'Kit/SOM/guide.pdf' });
    expect(itemsFromFileList([file, new File(['y'], 'loose.txt')]).map((i) => i.relativePath))
      .toEqual(['Kit/SOM/guide.pdf', 'loose.txt']);
  });

  it('walks dropped folders recursively, reading every page of entries', async () => {
    const fileEntry = (name: string) => ({
      isFile: true, isDirectory: false, name,
      file: (ok: (f: File) => void) => ok(new File(['x'], name)),
    });
    const dir = (name: string, pages: any[][]) => ({
      isFile: false, isDirectory: true, name,
      createReader: () => {
        let index = 0;
        return { readEntries: (ok: (entries: any[]) => void) => ok(pages[index++] || []) };
      },
    });
    const root = dir('Kit', [[fileEntry('a.pdf'), dir('Sub', [[fileEntry('b.pdf')]])], [fileEntry('c.pdf')]]);
    const out: UploadItem[] = [];
    await _test.walkEntry(root as any, '', out);
    expect(out.map((i) => i.relativePath)).toEqual(['Kit/a.pdf', 'Kit/Sub/b.pdf', 'Kit/c.pdf']);
  });
});
