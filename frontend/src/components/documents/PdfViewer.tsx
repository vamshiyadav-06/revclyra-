import { useCallback, useEffect, useRef, useState } from 'react';
import { ChevronDown, ChevronUp, Loader2, Maximize2, RotateCw, ZoomIn, ZoomOut } from 'lucide-react';
import { apiFetchDocumentPreview } from '../../services/api';
import { openPdf, type OpenedPdf, type PdfDocument } from './pdfjs';
import { MAX_ZOOM, MIN_ZOOM, clampPage, fitWidthScale, pageInView, zoomIn, zoomOut } from './previewModel';

interface PageSize {
  width: number;
  height: number;
}

type LoadState =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ready'; doc: PdfDocument; sizes: PageSize[] };

/** Renders one page into a canvas once it is near the viewport, at the current zoom and screen density. */
function PdfPageCanvas({ doc, pageNumber, size, scale, root }: {
  doc: PdfDocument;
  pageNumber: number;
  size: PageSize;
  scale: number;
  root: HTMLElement | null;
}) {
  const holderRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [near, setNear] = useState(typeof IntersectionObserver === 'undefined');
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const holder = holderRef.current;
    if (!holder || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver(
      (entries) => entries.forEach((entry) => entry.isIntersecting && setNear(true)),
      { root, rootMargin: '800px 0px' },
    );
    observer.observe(holder);
    return () => observer.disconnect();
  }, [root]);

  useEffect(() => {
    if (!near || !canvasRef.current) return;
    let cancelled = false;
    let task: { cancel: () => void; promise: Promise<unknown> } | null = null;
    const canvas = canvasRef.current;
    void doc.getPage(pageNumber).then((page) => {
      if (cancelled) return;
      const density = Math.min(window.devicePixelRatio || 1, 2);
      const viewport = page.getViewport({ scale: scale * density });
      canvas.width = Math.floor(viewport.width);
      canvas.height = Math.floor(viewport.height);
      task = page.render({ canvas, viewport });
      task.promise.then(() => setFailed(false)).catch((err: unknown) => {
        if (!cancelled && (err as { name?: string })?.name !== 'RenderingCancelledException') setFailed(true);
      });
    }).catch(() => !cancelled && setFailed(true));
    return () => {
      cancelled = true;
      task?.cancel();
    };
  }, [doc, pageNumber, scale, near]);

  const width = Math.floor(size.width * scale);
  const height = Math.floor(size.height * scale);
  // The page keeps white paper in both themes: it is the document itself, not application chrome.
  return (
    <div
      ref={holderRef}
      data-page={pageNumber}
      className="relative mx-auto bg-white ring-1 ring-control"
      style={{ width, height }}
      aria-label={`Page ${pageNumber}`}
    >
      <canvas ref={canvasRef} className="block" style={{ width, height }} />
      {failed && (
        <span className="absolute inset-0 flex items-center justify-center bg-surface-alt text-xs text-secondary">This page could not be shown.</span>
      )}
    </div>
  );
}

/** Page navigation and zoom over a continuously scrolling PDF (PDF.js). */
export function PdfViewer({ fileId, fetchPreview = apiFetchDocumentPreview }: {
  fileId: string;
  fetchPreview?: (fileId: string, signal?: AbortSignal) => Promise<ArrayBuffer>;
}) {
  const [attempt, setAttempt] = useState(0);
  // The result of the latest load, tagged with what was loaded; anything else still counts as loading.
  const loadKey = `${fileId}#${attempt}`;
  const [loaded, setLoaded] = useState<{ key: string; state: LoadState } | null>(null);
  const load: LoadState = loaded?.key === loadKey ? loaded.state : { status: 'loading' };
  const [zoom, setZoom] = useState<number | 'fit'>('fit');
  const [page, setPage] = useState(1);
  const [pageInput, setPageInput] = useState('1');
  const [viewerWidth, setViewerWidth] = useState(0);
  const scrollRef = useRef<HTMLDivElement>(null);
  const pageRef = useRef(1);
  const [scrollEl, setScrollEl] = useState<HTMLDivElement | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    let opened: OpenedPdf | null = null;
    (async () => {
      try {
        const data = await fetchPreview(fileId, controller.signal);
        opened = await openPdf(data);
        if (controller.signal.aborted) return;
        const { doc } = opened;
        const sizes: PageSize[] = [];
        for (let number = 1; number <= doc.numPages; number += 1) {
          const viewport = (await doc.getPage(number)).getViewport({ scale: 1 });
          sizes.push({ width: viewport.width, height: viewport.height });
        }
        if (!controller.signal.aborted) setLoaded({ key: loadKey, state: { status: 'ready', doc, sizes } });
      } catch (err) {
        if (!controller.signal.aborted) {
          const message = err instanceof Error && err.message ? err.message : 'The preview could not be loaded.';
          setLoaded({ key: loadKey, state: { status: 'error', message } });
        }
      }
    })();
    return () => {
      controller.abort();
      void opened?.close();
    };
  }, [fileId, fetchPreview, loadKey]);

  // Fit-to-width follows the panel as it is resized (the observer also reports the first size).
  useEffect(() => {
    const el = scrollEl;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver((entries) => setViewerWidth(entries[0]?.contentRect.width ?? el.clientWidth));
    observer.observe(el);
    return () => observer.disconnect();
  }, [scrollEl]);

  const sizes = load.status === 'ready' ? load.sizes : [];
  const pageCount = sizes.length;
  const scale = zoom === 'fit' ? fitWidthScale(viewerWidth, sizes.map((size) => size.width)) : zoom;

  const pageTops = useCallback((): number[] => {
    const el = scrollRef.current;
    if (!el) return [];
    return Array.from(el.querySelectorAll<HTMLElement>('[data-page]')).map((node) => node.offsetTop);
  }, []);

  const onScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    const current = pageInView(pageTops(), el.scrollTop, el.clientHeight);
    pageRef.current = current;
    setPage(current);
    setPageInput(String(current));
  };

  const scrollToPage = useCallback((target: number) => {
    const el = scrollRef.current;
    const top = pageTops()[target - 1];
    if (el && top !== undefined) el.scrollTop = Math.max(0, top - 12);
  }, [pageTops]);

  const goTo = (target: number) => {
    const next = clampPage(target, pageCount);
    scrollToPage(next);
    pageRef.current = next;
    setPage(next);
    setPageInput(String(next));
  };

  // Zooming reflows every page: keep the reader on the page they were reading.
  const ready = load.status === 'ready';
  useEffect(() => {
    if (ready) scrollToPage(pageRef.current);
  }, [scale, ready, scrollToPage]);

  const setScrollRefs = (el: HTMLDivElement | null) => {
    scrollRef.current = el;
    setScrollEl(el);
  };

  const toolButton =
    'inline-flex items-center justify-center w-8 h-8 rounded-lg text-secondary hover:text-ink hover:bg-hover disabled:opacity-40 disabled:pointer-events-none transition cursor-pointer';

  return (
    <div className="flex flex-col min-h-0 flex-1">
      <div className="flex items-center justify-between gap-2 px-3 py-1.5 border-b border-divider bg-panel/60">
        <div className="flex items-center gap-1" role="group" aria-label="Page navigation">
          <button type="button" className={toolButton} onClick={() => goTo(page - 1)} disabled={load.status !== 'ready' || page <= 1} title="Previous page" aria-label="Previous page">
            <ChevronUp className="w-4 h-4" />
          </button>
          <button type="button" className={toolButton} onClick={() => goTo(page + 1)} disabled={load.status !== 'ready' || page >= pageCount} title="Next page" aria-label="Next page">
            <ChevronDown className="w-4 h-4" />
          </button>
          <form
            className="flex items-center gap-1 text-xs text-secondary"
            onSubmit={(event) => { event.preventDefault(); goTo(Number(pageInput)); }}
          >
            <input
              aria-label="Page number"
              inputMode="numeric"
              value={pageInput}
              onChange={(event) => setPageInput(event.target.value.replace(/[^0-9]/g, '').slice(0, 5))}
              onBlur={() => goTo(Number(pageInput))}
              disabled={load.status !== 'ready'}
              className="w-10 h-7 rounded-md border border-divider bg-canvas text-center text-ink"
              style={{ fontSize: 12 }}
            />
            <span aria-live="polite">/ {pageCount || '–'}</span>
          </form>
        </div>
        <div className="flex items-center gap-1" role="group" aria-label="Zoom">
          <button type="button" className={toolButton} onClick={() => setZoom(zoomOut(scale))} disabled={load.status !== 'ready' || scale <= MIN_ZOOM + 0.001} title="Zoom out" aria-label="Zoom out">
            <ZoomOut className="w-4 h-4" />
          </button>
          <span className="w-12 text-center text-xs tabular-nums text-secondary" aria-label="Zoom level">{Math.round(scale * 100)}%</span>
          <button type="button" className={toolButton} onClick={() => setZoom(zoomIn(scale))} disabled={load.status !== 'ready' || scale >= MAX_ZOOM - 0.001} title="Zoom in" aria-label="Zoom in">
            <ZoomIn className="w-4 h-4" />
          </button>
          <button type="button" className={toolButton} onClick={() => setZoom('fit')} disabled={load.status !== 'ready' || zoom === 'fit'} title="Fit to width" aria-label="Fit to width">
            <Maximize2 className="w-4 h-4" />
          </button>
        </div>
      </div>

      <div ref={setScrollRefs} onScroll={onScroll} className="relative flex-1 min-h-0 overflow-auto bg-surface-alt">
        {load.status === 'loading' && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 text-sm text-secondary" role="status">
            <Loader2 className="w-5 h-5 animate-spin text-accent-text" />
            Loading preview…
          </div>
        )}
        {load.status === 'error' && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 px-6 text-center" role="alert">
            <p className="text-sm text-ink">{load.message}</p>
            <button type="button" onClick={() => setAttempt((n) => n + 1)} className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-divider bg-panel text-xs text-ink hover:border-orange-400 cursor-pointer">
              <RotateCw className="w-3.5 h-3.5" /> <span className="text-xs">Try again</span>
            </button>
          </div>
        )}
        {load.status === 'ready' && (
          <div className="flex flex-col gap-4 py-4 px-4 w-max min-w-full">
            {load.sizes.map((size, index) => (
              <PdfPageCanvas key={index} doc={load.doc} pageNumber={index + 1} size={size} scale={scale} root={scrollEl} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
