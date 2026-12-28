import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Clock, X } from 'lucide-react';
import { apiCancelLlmQueueTicket, apiGetLlmQueue, type LlmQueueTicket } from '../../services/api';
import { QUEUE_POLL_MS, pollQueue, queueLine } from './chatQueue';

interface ChatQueueStatusProps {
  /** An answer of this chat is being generated: poll while true. */
  active: boolean;
  pollMs?: number;
}

/**
 * The user's answers waiting for AI capacity (GET /api/llm/queue), refreshed while an answer is running.
 * It only shows itself when something is waiting; it keeps its own state, so the chat is never re-rendered
 * or interrupted by a refresh. Waiting answers can be cancelled; interrupted ones dismissed (DELETE).
 */
export const ChatQueueStatus: React.FC<ChatQueueStatusProps> = ({ active, pollMs = QUEUE_POLL_MS }) => {
  const [tickets, setTickets] = useState<LlmQueueTicket[]>([]);
  const [serverNow, setServerNow] = useState(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const mounted = useRef(true);

  const refresh = useCallback((signal?: AbortSignal) => apiGetLlmQueue(signal).then((status) => {
    if (!mounted.current || signal?.aborted) return;
    setTickets(status.tickets);
    setServerNow(status.generated_at);
  }).catch(() => {
    // A failed refresh keeps the last view; the next poll tries again (never disturbs the chat).
  }), []);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => pollQueue(active, pollMs, refresh), [active, pollMs, refresh]);

  const cancel = (ticket: LlmQueueTicket) => {
    setBusy(ticket.id);
    setError(null);
    apiCancelLlmQueueTicket(ticket.id)
      .then(() => {
        if (mounted.current) setTickets((prev) => prev.filter((t) => t.id !== ticket.id));
      })
      .catch(() => {
        if (mounted.current) setError('Could not cancel. Please try again.');
      })
      .finally(() => {
        if (mounted.current) setBusy(null);
      });
  };

  if (!tickets.length) return null;
  return (
    <div className="chat-queue-status mx-auto w-full max-w-3xl px-4" role="status" aria-live="polite">
      {tickets.map((ticket) => (
        <div
          key={ticket.id}
          className="mb-2 flex items-center gap-3 rounded-xl border border-divider bg-panel/95 px-3.5 py-2 text-sm text-ink shadow-sm"
          data-testid="queue-ticket"
        >
          <Clock className="h-4 w-4 shrink-0 text-accent-text" aria-hidden="true" />
          <span className="flex-1">{queueLine(ticket, serverNow)}</span>
          {ticket.status !== 'processing' && (
            <button
              type="button"
              onClick={() => cancel(ticket)}
              disabled={busy === ticket.id}
              className="inline-flex items-center gap-1 rounded-lg border border-divider px-2 py-1 text-xs font-medium hover:bg-hover disabled:opacity-50 cursor-pointer"
            >
              <X className="h-3.5 w-3.5" aria-hidden="true" />
              {ticket.status === 'interrupted' ? 'Dismiss' : 'Cancel'}
            </button>
          )}
        </div>
      ))}
      {error && <p className="mb-2 text-xs text-red-500" role="alert">{error}</p>}
    </div>
  );
};
