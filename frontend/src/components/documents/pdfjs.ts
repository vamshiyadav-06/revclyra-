/**
 * PDF.js, loaded on first use so the chat's entry bundle does not carry it. The worker is a same-origin file
 * emitted by Vite (allowed by `worker-src 'self'` in the build's Content-Security-Policy).
 *
 * The legacy build is used on purpose: the modern build needs very recent JavaScript (for example
 * Uint8Array.prototype.toHex) that managed corporate browsers may not have yet.
 */
import type * as PdfJs from 'pdfjs-dist/legacy/build/pdf.mjs';

export type PdfJsModule = typeof PdfJs;
export type PdfDocument = PdfJs.PDFDocumentProxy;
export type PdfPage = PdfJs.PDFPageProxy;

let loading: Promise<PdfJsModule> | null = null;

export const loadPdfJs = (): Promise<PdfJsModule> => {
  if (!loading) {
    loading = Promise.all([import('pdfjs-dist/legacy/build/pdf.mjs'), import('pdfjs-dist/legacy/build/pdf.worker.min.mjs?url')])
      .then(([pdfjs, worker]) => {
        pdfjs.GlobalWorkerOptions.workerSrc = worker.default;
        return pdfjs;
      })
      .catch((err) => {
        loading = null; // a failed chunk download can be retried
        throw err;
      });
  }
  return loading;
};

export interface OpenedPdf {
  doc: PdfDocument;
  /** Frees the document and its worker resources. */
  close: () => Promise<void>;
}

/** Opens a PDF from its bytes (the preview is fetched with the user's login, never by URL). */
export const openPdf = async (data: ArrayBuffer): Promise<OpenedPdf> => {
  const pdfjs = await loadPdfJs();
  const task = pdfjs.getDocument({ data: new Uint8Array(data), enableXfa: false });
  const doc = await task.promise;
  return { doc, close: () => task.destroy() };
};
