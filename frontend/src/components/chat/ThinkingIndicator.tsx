import { useEffect, useState, type CSSProperties } from 'react';
import signatureRcLoader from '../../assets/signature-rc-loader.svg?no-inline';
import { brandMark } from '../../brand';
import './thinking-indicator.css';

const moduleTerms = {
  SOM: /\b(?:som|subscription[- ](?:orders?|management)|manag(?:e|ing) subscriptions?|provider (?:orders?|contracts?)|solution quotations?)\b/i,
  CC: /\b(?:cc|rating|charging|charge plans?|range tables?|pricing trees?|core tool)\b/i,
  CI: /\b(?:ci\d?|billing|invoic(?:e|es|ed|ing)|billable items?|consumption items?)\b/i,
  'FI-CA': /\b(?:fi[-\s]?ca|contract account(?:s|ing)?|payments?|open items?|dfkkop)\b/i,
};

const moduleSequence = ['SOM', 'CC', 'CI', 'FI-CA'] as const;
const stepMs = 1900;
const revealMs = 650;

export function thinkingTopic(prompt: string) {
  // These display labels use the user's question, excluding any attachment filenames.
  const question = prompt.replace(/^\[Attached:\s*.+?\]\n\n/, '');
  const modules = Object.entries(moduleTerms).filter(([, terms]) => terms.test(question));
  if (modules.length > 1 || /\b(?:end[- ]to[- ]end|cross[- ]module|order[- ]to[- ]cash|quote[- ]to[- ]cash|billing and revenue innovation management)\b/i.test(question)) {
    return 'BRIM';
  }
  if (modules.length === 1) return modules[0][0];
  if (/\bbrim\b/i.test(question)) return 'BRIM';
  if (/\b(?:sap|s\/4hana|abap|fiori|cds views?|pfcg)\b/i.test(question)) return 'SAP';
  return 'Processing';
}

export function ThinkingIndicator({ prompt = '', stage, showFinalTopic = false }: {
  prompt?: string;
  stage?: string | null;
  showFinalTopic?: boolean;
}) {
  const topic = thinkingTopic(prompt);
  const [firstRevealComplete, setFirstRevealComplete] = useState(false);
  // High can report generation immediately. Let the first label reveal while the row is still mounted.
  useEffect(() => {
    const timer = window.setTimeout(() => setFirstRevealComplete(true), revealMs);
    return () => window.clearTimeout(timer);
  }, []);

  const isCycling = !showFinalTopic || !firstRevealComplete;
  const tooltip = stage && /^thinking[.…]*$/i.test(stage.trim()) ? 'Processing' : stage;
  const stepStyle = (index: number): CSSProperties => ({ animationDelay: `${index * stepMs}ms` });

  return (
    <div role="status" title={tooltip || undefined} className="thinking-indicator inline-flex items-center gap-[8px] text-sm select-none">
      <span className="sr-only">Processing</span>
      <picture className="size-8 shrink-0">
        <source media="(prefers-reduced-motion: reduce)" srcSet={brandMark} />
        <img src={signatureRcLoader} alt="" className="size-full" />
      </picture>
      <span aria-hidden="true" className="inline-flex items-center gap-[6px]">
        <span className="thinking-label font-medium text-accent-text">
          {isCycling && moduleSequence.map((label, index) => (
            <span key={label} className="thinking-label-step" style={stepStyle(index)}>{label}</span>
          ))}
          <span className={isCycling ? 'thinking-label-reduced' : 'thinking-label-final'}>
            {topic}
          </span>
        </span>
        <span className="thinking-dots inline-flex shrink-0 items-center gap-[4px]">
          <span
            className="w-1.5 h-1.5 rounded-full bg-orange-500 animate-bounce"
            style={{ animationDuration: '0.9s', animationDelay: '0ms' }}
          />
          <span
            className="w-1.5 h-1.5 rounded-full bg-orange-500 animate-bounce"
            style={{ animationDuration: '0.9s', animationDelay: '180ms' }}
          />
          <span
            className="w-1.5 h-1.5 rounded-full bg-orange-500 animate-bounce"
            style={{ animationDuration: '0.9s', animationDelay: '360ms' }}
          />
        </span>
      </span>
    </div>
  );
}
