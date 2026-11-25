import type { BrimCoverage } from '../../../services/api';
import { coverageGaps, coverageHeadline } from './brimFormat';

const SEGMENTS: Array<{ key: 'matching' | 'requires_verification' | 'limited'; className: string }> = [
  { key: 'matching', className: 'adm-evidence-seg is-matching' },
  { key: 'requires_verification', className: 'adm-evidence-seg is-verify' },
  { key: 'limited', className: 'adm-evidence-seg is-limited' },
];

/**
 * Preliminary Topic Coverage of one folder: a segmented bar (matching / to verify / limited; the empty rest is
 * "no evidence") with the figures in text, so the bar itself is decorative.
 */
export function BrimCoverageBar({ coverage }: { coverage: BrimCoverage }) {
  const total = coverage.total || 1;
  return (
    <span className="adm-evidence">
      <span className="adm-evidence-track" aria-hidden="true">
        {SEGMENTS.map(({ key, className }) =>
          coverage[key] > 0 ? <span key={key} className={className} style={{ width: `${(coverage[key] / total) * 100}%` }} /> : null,
        )}
      </span>
      <span className="adm-evidence-text">
        <strong>{coverageHeadline(coverage)}</strong>
        <small>{coverageGaps(coverage)}</small>
      </span>
    </span>
  );
}
