import React, { useEffect, useState } from 'react';
import { ShieldCheck, X } from 'lucide-react';
import type { TokenUsage } from '../../types';
import { savingsMessage } from './tokenSavings';
import { DUST, WIPE_MS, scheduleDissolve } from './toastDissolve';

interface SavedToastPillProps {
  text: string;
  detail: string;
  /** Its time is up: it dissolves into dust. */
  leaving: boolean;
  onClose: () => void;
}

export const SavedToastPill: React.FC<SavedToastPillProps> = ({ text, detail, leaving, onClose }) => (
  <div className={`relative max-w-full ${leaving ? '' : 'pointer-events-auto'}`}>
    <div
      role="status"
      title={detail}
      style={leaving ? { animationDuration: `${WIPE_MS}ms` } : undefined}
      className={`w-max max-w-full flex items-center gap-2 rounded-full border px-3 py-1.5 shadow-lg backdrop-blur-md whitespace-nowrap bg-emerald-50/95 dark:bg-emerald-950/90 border-emerald-200 dark:border-emerald-800/60 text-emerald-900 dark:text-emerald-100 ${
        leaving ? 'toast-dissolve' : 'animate-[modal-enter_.25s_ease-out]'
      }`}
    >
      <ShieldCheck className="size-4 shrink-0 text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
      <span className="min-w-0 truncate text-xs font-semibold">{text}</span>
      <button
        type="button"
        onClick={onClose}
        aria-label="Close"
        className="p-1 -m-1 shrink-0 rounded-full opacity-60 hover:opacity-100 transition cursor-pointer"
      >
        <X className="size-3.5" />
      </button>
    </div>
    {leaving && (
      <div aria-hidden="true" className="absolute inset-0 text-emerald-600 dark:text-emerald-400">
        {DUST.map((speck) => (
          <i
            key={speck.left}
            className="toast-dust"
            style={{
              left: `${speck.left}%`,
              top: `${speck.top}%`,
              width: speck.size,
              height: speck.size,
              animationDelay: `${speck.delay}ms`,
              animationDuration: `${speck.life}ms`,
              '--dust-x': `${speck.dx}px`,
              '--dust-y': `${speck.dy}px`,
            } as React.CSSProperties}
          />
        ))}
      </div>
    )}
  </div>
);

interface TokenSavedToastProps {
  /** Figures of the answer that just completed; null hides the popup. Shown for every answer. */
  usage: TokenUsage | null;
  onClose: () => void;
}

/** One-line popup after every answer, directly above the message box: the tokens saved compared with other AI
 *  chatbots. It floats over the end of the conversation, so nothing moves when it appears or closes, and turns to
 *  dust when its time is up. Render it just before the message box. */
export const TokenSavedToast: React.FC<TokenSavedToastProps> = ({ usage, onClose }) => {
  // The answer whose popup is dissolving, so the next answer's popup starts whole without a reset.
  const [leaving, setLeaving] = useState<TokenUsage | null>(null);

  // `onClose` must be stable (useCallback), or every parent render restarts the timer.
  useEffect(() => {
    if (!usage) return;
    const reduceMotion = typeof window.matchMedia === 'function'
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    return scheduleDissolve(() => setLeaving(usage), onClose, reduceMotion);
  }, [usage, onClose]);

  if (!usage) return null;
  const message = savingsMessage(usage);

  return (
    <div className="relative z-30 w-full max-w-4xl mx-auto">
      <div className="absolute inset-x-4 bottom-0 flex justify-center pointer-events-none">
        <SavedToastPill text={message.text} detail={message.detail} leaving={leaving === usage} onClose={onClose} />
      </div>
    </div>
  );
};
