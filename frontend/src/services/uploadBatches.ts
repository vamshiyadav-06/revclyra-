/**
 * Folder uploads of any size for the Super Admin knowledge base.
 *
 * The browser walks dropped or picked folders (nested ones included), keeps each file's relative path so the
 * server can preserve the folder structure, filters out files the server would reject anyway, and sends the
 * rest in batches that respect the server's per-request limits (GET /documents/upload-config). Batches go one
 * at a time, so a 10,000-file folder never becomes one huge request, and a failed batch does not stop the rest.
 */

export interface UploadItem {
  file: File;
  /** Path inside the selected folder, e.g. "Billing/SOM/guide.pdf"; just the file name for loose files. */
  relativePath: string;
}

export interface UploadLimits {
  max_file_bytes: number;
  max_request_bytes: number;
  max_files_per_request: number;
  allowed_extensions: string[];
}

export interface UploadPlan {
  batches: UploadItem[][];
  tooLarge: UploadItem[];
  unsupported: UploadItem[];
  hidden: UploadItem[];
}

export interface UploadSummary {
  registered: number;
  duplicates: number;
  failed: { name: string; error: string }[];
  skipped: number;
  batchesDone: number;
  batchesTotal: number;
}

export interface UploadProgress {
  filesSent: number;
  filesTotal: number;
  bytesSent: number;
  bytesTotal: number;
  batchesDone: number;
  batchesTotal: number;
}

type BatchResponse = {
  registered_count: number;
  duplicate_count?: number;
  errors?: { filename?: string; error?: string }[];
};

const extensionOf = (name: string): string => {
  const dot = name.lastIndexOf('.');
  return dot >= 0 ? name.slice(dot).toLowerCase() : '';
};

const isHiddenPath = (path: string): boolean =>
  path.split('/').some((part) => part.startsWith('.') || part === '__MACOSX' || part.toLowerCase() === 'thumbs.db');

/** Items from an <input type="file" webkitdirectory> or a plain multi-file input. */
export const itemsFromFileList = (files: FileList | File[]): UploadItem[] =>
  Array.from(files).map((file) => ({
    file,
    relativePath: ((file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name).replace(/\\/g, '/'),
  }));

/** Splits the selection into request-sized batches and lists what the server would reject. */
export const planUploadBatches = (items: UploadItem[], limits: UploadLimits): UploadPlan => {
  const allowed = new Set(limits.allowed_extensions.map((ext) => ext.toLowerCase()));
  const plan: UploadPlan = { batches: [], tooLarge: [], unsupported: [], hidden: [] };
  let batch: UploadItem[] = [];
  let batchBytes = 0;
  const maxFiles = Math.max(1, limits.max_files_per_request);
  for (const item of items) {
    if (isHiddenPath(item.relativePath)) {
      plan.hidden.push(item);
      continue;
    }
    if (!allowed.has(extensionOf(item.file.name))) {
      plan.unsupported.push(item);
      continue;
    }
    if (item.file.size > limits.max_file_bytes || item.file.size > limits.max_request_bytes || item.file.size === 0) {
      plan.tooLarge.push(item);
      continue;
    }
    if (batch.length >= maxFiles || batchBytes + item.file.size > limits.max_request_bytes) {
      plan.batches.push(batch);
      batch = [];
      batchBytes = 0;
    }
    batch.push(item);
    batchBytes += item.file.size;
  }
  if (batch.length) plan.batches.push(batch);
  return plan;
};

/**
 * Sends the batches one after another. A batch that fails (network or server error) is retried once and then
 * counted as failed; the remaining batches still go. `shouldStop` lets the admin cancel between batches.
 */
export const uploadInBatches = async (
  plan: UploadPlan,
  upload: (files: File[], relativePaths: string[]) => Promise<BatchResponse>,
  onProgress?: (progress: UploadProgress) => void,
  shouldStop?: () => boolean,
): Promise<UploadSummary> => {
  const filesTotal = plan.batches.reduce((n, b) => n + b.length, 0);
  const bytesTotal = plan.batches.reduce((n, b) => n + b.reduce((m, i) => m + i.file.size, 0), 0);
  const summary: UploadSummary = {
    registered: 0,
    duplicates: 0,
    failed: [],
    skipped: plan.tooLarge.length + plan.unsupported.length,
    batchesDone: 0,
    batchesTotal: plan.batches.length,
  };
  let filesSent = 0;
  let bytesSent = 0;
  onProgress?.({ filesSent, filesTotal, bytesSent, bytesTotal, batchesDone: 0, batchesTotal: plan.batches.length });
  for (const batch of plan.batches) {
    if (shouldStop?.()) break;
    const files = batch.map((item) => item.file);
    const paths = batch.map((item) => item.relativePath);
    let response: BatchResponse | null = null;
    let lastError = '';
    for (let attempt = 0; attempt < 2 && response === null; attempt += 1) {
      try {
        response = await upload(files, paths);
      } catch (err: any) {
        lastError = err?.message || 'Upload failed';
      }
    }
    if (response) {
      summary.registered += response.registered_count || 0;
      summary.duplicates += response.duplicate_count || 0;
      for (const error of response.errors || []) {
        summary.failed.push({ name: error.filename || 'file', error: error.error || 'UPLOAD_FAILED' });
      }
    } else {
      for (const item of batch) summary.failed.push({ name: item.relativePath, error: lastError });
    }
    filesSent += batch.length;
    bytesSent += batch.reduce((m, i) => m + i.file.size, 0);
    summary.batchesDone += 1;
    onProgress?.({ filesSent, filesTotal, bytesSent, bytesTotal, batchesDone: summary.batchesDone, batchesTotal: plan.batches.length });
  }
  return summary;
};

// ---------------------------------------------------------------------------- drag and drop of folders

interface EntryLike {
  isFile: boolean;
  isDirectory: boolean;
  name: string;
  fullPath?: string;
  file?: (success: (file: File) => void, failure?: (err: unknown) => void) => void;
  createReader?: () => { readEntries: (success: (entries: EntryLike[]) => void, failure?: (err: unknown) => void) => void };
}

const readAllEntries = async (entry: EntryLike): Promise<EntryLike[]> => {
  const reader = entry.createReader!();
  const all: EntryLike[] = [];
  // readEntries returns at most ~100 entries per call; keep reading until it returns none.
  for (;;) {
    const chunk = await new Promise<EntryLike[]>((resolve, reject) => reader.readEntries(resolve, reject));
    if (!chunk.length) return all;
    all.push(...chunk);
  }
};

const walkEntry = async (entry: EntryLike, prefix: string, out: UploadItem[]): Promise<void> => {
  const path = prefix ? `${prefix}/${entry.name}` : entry.name;
  if (entry.isFile && entry.file) {
    const file = await new Promise<File>((resolve, reject) => entry.file!(resolve, reject));
    out.push({ file, relativePath: path });
  } else if (entry.isDirectory && entry.createReader) {
    for (const child of await readAllEntries(entry)) {
      await walkEntry(child, path, out);
    }
  }
};

/** Files from a drop, walking dropped folders recursively. Falls back to the flat file list. */
export const itemsFromDrop = async (dataTransfer: DataTransfer): Promise<UploadItem[]> => {
  const entries: EntryLike[] = [];
  for (const item of Array.from(dataTransfer.items || [])) {
    const entry = (item as DataTransferItem & { webkitGetAsEntry?: () => EntryLike | null }).webkitGetAsEntry?.();
    if (entry) entries.push(entry);
  }
  if (!entries.length) return itemsFromFileList(dataTransfer.files);
  const out: UploadItem[] = [];
  for (const entry of entries) {
    await walkEntry(entry, '', out);
  }
  return out;
};

export const _test = { walkEntry, isHiddenPath };
