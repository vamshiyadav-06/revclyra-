/**
 * Shares one request between callers in the same synchronous turn. The Super Admin header bell and the
 * Dashboard both load the organisation and lockout lists when a page opens, the tab regains focus or admin
 * data changes; those triggers reach both in one turn, so they now send one request instead of two each
 * (audit FE-26). A call in a later turn always starts a fresh request, so a reload after an approval can
 * never receive a response that was requested before it.
 */
export function coalesceSameTurn<T>(load: () => Promise<T>): () => Promise<T> {
  let shared: Promise<T> | null = null;
  return () => {
    if (shared) return shared;
    const request = load();
    shared = request;
    queueMicrotask(() => {
      if (shared === request) shared = null;
    });
    return request;
  };
}
