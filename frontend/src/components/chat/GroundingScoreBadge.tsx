import React, { useState } from 'react';
import { CheckCircle2, Sparkles, AlertCircle, Info, Target } from 'lucide-react';
import type { Message } from '../../types';

interface GroundingScoreBadgeProps {
  score?: number | null;
  verificationStatus?: Message['verification_status'];
}

export const GroundingScoreBadge: React.FC<GroundingScoreBadgeProps> = ({
  score,
  verificationStatus
}) => {
  const [showTooltip, setShowTooltip] = useState(false);

  if (score === undefined || score === null) return null;

  const pct = Math.max(1, Math.min(99, Math.round(score * 100)));

  // Honest score display aligned with recalibrated grounding scoring
  let colorStyles = 'bg-success-soft text-success border-success/40 shadow-sm';
  let label = 'Grounding';
  let Icon = CheckCircle2;
  let description = `Evidence grounding: ${pct}%. Measures how well the answer is supported by retrieved documentation.`;

  if (pct >= 80) {
    colorStyles = 'bg-success-soft text-success border-success/50 shadow-sm';
    label = 'Grounding';
    Icon = CheckCircle2;
    description = `Strong grounding (${pct}%). Answer well-supported by internal SAP documentation with high claim verification.`;
  } else if (pct >= 65) {
    colorStyles = 'bg-orange-500/15 text-accent-text border-orange-500/35 shadow-sm shadow-orange-100 dark:shadow-orange-950/30';
    label = 'Grounding';
    Icon = Target;
    description = `Good grounding (${pct}%). Most claims verified against indexed documentation. Some supplementation.`;
  } else if (pct >= 50) {
    colorStyles = 'bg-warning-soft text-warning border-warning/35';
    label = 'Grounding';
    Icon = Sparkles;
    description = `Moderate grounding (${pct}%). Partial evidence match. Web search may have been triggered (60-70% range).`;
  } else {
    colorStyles = 'bg-error-soft text-error border-error/30';
    label = 'Low Evidence';
    Icon = AlertCircle;
    description = `Low grounding (${pct}%). Insufficient evidence in indexed documents. Answer relies on general domain knowledge.`;
  }

  return (
    <div className="relative inline-flex items-center">
      <button
        type="button"
        onClick={() => setShowTooltip(!showTooltip)}
        onMouseEnter={() => setShowTooltip(true)}
        onMouseLeave={() => setShowTooltip(false)}
        className={`flex items-center gap-1.5 whitespace-nowrap px-2.5 py-0.5 rounded-full border ${colorStyles} transition hover:scale-105 active:scale-95 cursor-pointer backdrop-blur-md`}
      >
        <Icon className="w-3.5 h-3.5 shrink-0" />
        {/* Text size on the label: index.css sets button{font:inherit} outside any layer, which
            beats Tailwind's text-size utilities on the <button> itself. */}
        <span className="text-xs leading-[18px] font-semibold">{label}: {pct}%</span>
        <Info className="w-3 h-3 opacity-60 ml-0.5" />
      </button>

      {showTooltip && (
        <div className="absolute bottom-full left-0 mb-2 w-72 p-3 bg-panel border border-divider rounded-xl shadow-2xl z-30 text-xs text-ink dark:text-secondary pointer-events-none animate-in fade-in zoom-in-95">
          <div className="font-semibold text-ink mb-1 flex items-center justify-between">
            <span className="flex items-center gap-1.5 text-accent-text">
              <CheckCircle2 className="w-3.5 h-3.5" />
              Evidence Verification
            </span>
            <span className="text-[10px] font-semibold px-2 py-0.5 bg-success-soft text-success border border-success/30 rounded-full capitalize">
              {verificationStatus || 'Verified'} • {pct}%
            </span>
          </div>
          <p className="text-[11px] leading-relaxed text-secondary mt-1">
            {description}
          </p>
        </div>
      )}
    </div>
  );
};
