import { useEffect, useRef } from 'react';
import { Zap } from 'lucide-react';
import { createTokenGlide, liveTokens } from './liveTokens';
import { compactTokens } from './tokenSavings';

/** Shown under the loading animation while an answer is generated: "Generating response..." and the tokens
 *  consumed so far in thousands ("1.2k consumed"). Only the figure moves; it starts at 0 for every answer,
 *  follows the live `usage` figures and settles on the final count. The figure is written straight to its text
 *  node, so animating it costs no React renders. */
export function TokenConsumedCounter({ indent = false }: { indent?: boolean }) {
  const valueRef = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    const reduceMotion = typeof window.matchMedia === 'function'
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    let painted = '';
    const glide = createTokenGlide(
      (tokens) => {
        const text = compactTokens(tokens);
        if (text !== painted && valueRef.current) valueRef.current.textContent = painted = text;
      },
      {
        now: () => performance.now(),
        frame: (callback) => requestAnimationFrame(callback),
        cancel: (handle) => cancelAnimationFrame(handle),
      },
      reduceMotion,
    );
    glide.to(liveTokens.get());
    const unsubscribe = liveTokens.subscribe(glide.to);
    return () => {
      unsubscribe();
      glide.stop();
    };
  }, []);

  return (
    <div className={`mt-1 flex flex-col gap-1 text-xs text-secondary select-none ${indent ? 'pl-10' : 'mb-2'}`}>
      <span>Generating response...</span>
      <span className="inline-flex items-center gap-1.5">
        <Zap className="size-3.5 shrink-0 text-accent-text" aria-hidden="true" />
        <span ref={valueRef} className="tabular-nums font-semibold text-ink">0k</span>
        <span>consumed</span>
      </span>
    </div>
  );
}
