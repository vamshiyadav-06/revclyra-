/**
 * Pure logic of the document preview workspace: which documents a chat links, which can be previewed, zoom
 * steps, panel width limits and the page in view. Kept free of React and the DOM so it is unit tested directly.
 */
import type { GeneratedDocument, Message } from '../../types';

const LINK = /\]\(\/generated-files\/([0-9a-f]{32})\)/g;

/** Ids of generated files linked in the chat's assistant messages, in order of appearance. */
export const linkedDocumentIds = (messages: Pick<Message, 'role' | 'content'>[]): string[] => {
  const ids: string[] = [];
  for (const message of messages) {
    if (message.role !== 'assistant') continue;
    for (const match of message.content.matchAll(LINK)) {
      if (!ids.includes(match[1])) ids.push(match[1]);
    }
  }
  return ids;
};

/** A preview exists or is on its way (Word documents are converted; PDFs are their own preview). */
export const isPreviewable = (doc: GeneratedDocument): boolean => doc.preview.status !== 'not_applicable';

export const isPreviewInProgress = (doc: GeneratedDocument): boolean =>
  doc.available && (doc.preview.status === 'pending' || doc.preview.status === 'processing');

export const isPreviewReady = (doc: GeneratedDocument): boolean => doc.available && doc.preview.status === 'ready';

/** Short status line for a document card or the panel header. */
export const previewStatusText = (doc: GeneratedDocument): string => {
  if (!doc.available) return 'No longer available';
  switch (doc.preview.status) {
    case 'pending':
    case 'processing':
      return 'Preparing preview…';
    case 'ready':
      return doc.preview.page_count ? `Preview ready · ${doc.preview.page_count} page${doc.preview.page_count === 1 ? '' : 's'}` : 'Preview ready';
    case 'failed':
      return 'Preview unavailable';
    default:
      return '';
  }
};

/** File name of the downloadable PDF preview. */
export const previewPdfName = (filename: string): string => `${filename.replace(/\.[^./\\]+$/, '') || 'document'}.pdf`;

/** Label of the original-file download button. */
export const originalDownloadLabel = (doc: Pick<GeneratedDocument, 'format'>): string =>
  doc.format === 'docx' ? 'Download DOCX' : `Download ${doc.format.toUpperCase()}`;

// ------------------------------------------------------------------------------------------------ zoom

export const ZOOM_STEPS = [0.5, 0.67, 0.75, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3];
export const MIN_ZOOM = ZOOM_STEPS[0];
export const MAX_ZOOM = ZOOM_STEPS[ZOOM_STEPS.length - 1];

export const zoomIn = (current: number): number => ZOOM_STEPS.find((step) => step > current + 0.001) ?? MAX_ZOOM;

export const zoomOut = (current: number): number =>
  [...ZOOM_STEPS].reverse().find((step) => step < current - 0.001) ?? MIN_ZOOM;

/** Scale at which the widest page fills the available width (minus padding), within the zoom limits. */
export const fitWidthScale = (availableWidth: number, pageWidths: number[], padding = 32): number => {
  const widest = Math.max(0, ...pageWidths);
  if (!widest || availableWidth <= padding) return 1;
  return Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, (availableWidth - padding) / widest));
};

// ------------------------------------------------------------------------------------------------ pages

/**
 * The page "in view": the last page whose top is above a line a third of the way down the viewport.
 * `pageTops` are the pages' offsets inside the scroll container, in order.
 */
export const pageInView = (pageTops: number[], scrollTop: number, viewportHeight: number): number => {
  const line = scrollTop + viewportHeight / 3;
  let page = 1;
  pageTops.forEach((top, index) => {
    if (top <= line) page = index + 1;
  });
  return page;
};

export const clampPage = (page: number, pageCount: number): number =>
  Math.min(Math.max(1, Math.round(Number.isFinite(page) ? page : 1)), Math.max(1, pageCount));

// ------------------------------------------------------------------------------------------------ panel

export const PANEL_MIN_WIDTH = 340;
/** The chat keeps at least this much room beside the panel. */
export const CHAT_MIN_WIDTH = 380;
export const PANEL_DEFAULT_RATIO = 0.45;
export const PANEL_WIDTH_KEY = 'revclyra.documentPreview.width';

export const clampPanelWidth = (width: number, containerWidth: number): number => {
  const max = Math.max(PANEL_MIN_WIDTH, containerWidth - CHAT_MIN_WIDTH);
  return Math.round(Math.min(Math.max(width, PANEL_MIN_WIDTH), max));
};

export const defaultPanelWidth = (containerWidth: number): number =>
  clampPanelWidth(containerWidth * PANEL_DEFAULT_RATIO, containerWidth);
