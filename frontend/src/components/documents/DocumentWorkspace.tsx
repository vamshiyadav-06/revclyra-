import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent, type ReactNode } from 'react';
import { PANEL_WIDTH_KEY, clampPanelWidth, defaultPanelWidth } from './previewModel';

const readStoredWidth = (): number | null => {
  try {
    const value = Number(localStorage.getItem(PANEL_WIDTH_KEY));
    return Number.isFinite(value) && value > 0 ? value : null;
  } catch {
    return null;
  }
};

/**
 * Two-panel chat workspace: the existing chat column on the left, the document panel on the right when one
 * is open. On large screens the divider can be dragged (or moved with the arrow keys) and the width is
 * remembered; on smaller screens the panel covers the chat until it is closed.
 */
export function DocumentWorkspace({ chat, panel }: { chat: ReactNode; panel: ReactNode | null }) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState<number | null>(readStoredWidth);
  const [dragging, setDragging] = useState(false);
  // The workspace's own width (the app sidebar takes the rest), measured by an observer, so the panel stays
  // within bounds as the window or the sidebar changes.
  const [containerWidth, setContainerWidth] = useState(() => (typeof window !== 'undefined' ? window.innerWidth : 1280));
  const effectiveWidth = clampPanelWidth(width ?? defaultPanelWidth(containerWidth), containerWidth);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver((entries) => setContainerWidth(entries[0]?.contentRect.width ?? el.clientWidth));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const commit = (next: number) => {
    const clamped = clampPanelWidth(next, containerWidth);
    setWidth(clamped);
    try {
      localStorage.setItem(PANEL_WIDTH_KEY, String(clamped));
    } catch {
      // Private mode: the width just is not remembered.
    }
  };

  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.currentTarget.setPointerCapture?.(event.pointerId);
    setDragging(true);
  };
  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    if (!dragging || !containerRef.current) return;
    const rect = containerRef.current.getBoundingClientRect();
    setWidth(clampPanelWidth(rect.right - event.clientX, rect.width));
  };
  const onPointerUp = (event: PointerEvent<HTMLDivElement>) => {
    if (!dragging) return;
    setDragging(false);
    event.currentTarget.releasePointerCapture?.(event.pointerId);
    commit(effectiveWidth);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'ArrowLeft') commit(effectiveWidth + 32);
    else if (event.key === 'ArrowRight') commit(effectiveWidth - 32);
    else return;
    event.preventDefault();
  };

  return (
    <div
      ref={containerRef}
      className={`flex-1 flex h-full min-h-0 min-w-0 relative ${dragging ? 'select-none cursor-col-resize' : ''}`}
    >
      {chat}
      {panel && (
        <>
          <div
            role="separator"
            aria-orientation="vertical"
            aria-label="Resize document preview"
            aria-valuenow={effectiveWidth}
            tabIndex={0}
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerUp}
            onPointerCancel={onPointerUp}
            onKeyDown={onKeyDown}
            className="hidden lg:block w-1.5 shrink-0 cursor-col-resize bg-divider/60 hover:bg-orange-400/60 focus-visible:bg-orange-400/80 transition-colors"
          />
          <aside
            className="document-preview-pane fixed inset-0 z-40 flex flex-col bg-canvas lg:static lg:z-auto lg:shrink-0 lg:border-l lg:border-divider"
            style={{ '--document-preview-width': `${effectiveWidth}px` } as CSSProperties}
          >
            {panel}
          </aside>
        </>
      )}
    </div>
  );
}
