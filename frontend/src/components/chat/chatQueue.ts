import type { LlmQueueTicket } from '../../services/api';

export const QUEUE_POLL_MS = 2000;
/** After an answer ends, look once more: an answer interrupted by a server restart is reported then. */
export const QUEUE_SETTLE_MS = 1500;

/** Seconds until capacity is expected, measured on the server's clock (no client clock skew). */
export function estimatedWaitSeconds(ticket: LlmQueueTicket, serverNow: number): number | null {
  if (ticket.retry_at == null) return null;
  return Math.max(0, Math.ceil(ticket.retry_at - serverNow));
}

export function queueLine(ticket: LlmQueueTicket, serverNow: number): string {
  if (ticket.status === 'interrupted') {
    return 'This answer was interrupted by a server restart. Please send your question again.';
  }
  if (ticket.status === 'processing') return 'Capacity is available. Starting your answer…';
  const place = ticket.position <= 0 ? 'You are next in line' : `Position ${ticket.position + 1} in line`;
  const wait = estimatedWaitSeconds(ticket, serverNow);
  const estimate = wait == null ? '' : wait === 0 ? ' · starting shortly' : ` · estimated wait about ${wait} s`;
  return `Waiting for AI capacity. ${place}${estimate}`;
}

/**
 * While `active`: load now, then again `pollMs` after each load finishes (never two at once). Otherwise one
 * load after QUEUE_SETTLE_MS. Returns the stop function (aborts the load in flight, clears the timer).
 */
export function pollQueue(active: boolean, pollMs: number, load: (signal: AbortSignal) => Promise<void>): () => void {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const loop = () => {
    void load(controller.signal).finally(() => {
      if (!controller.signal.aborted) timer = setTimeout(loop, pollMs);
    });
  };
  if (active) {
    loop();
  } else {
    timer = setTimeout(() => { void load(controller.signal); }, QUEUE_SETTLE_MS);
  }
  return () => {
    controller.abort();
    if (timer) clearTimeout(timer);
  };
}
