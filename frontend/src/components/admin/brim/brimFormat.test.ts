import { describe, expect, it } from 'vitest';
import type { BrimCoverage, BrimFolderDocument, BrimTopic } from '../../../services/api';
import {
  RESET_TO_AUTOMATIC,
  TOPIC_STATUS_LABELS,
  confidenceLabel,
  coverageGaps,
  coverageHeadline,
  formatBytes,
  isBrimCategory,
  plural,
  planMove,
  sortTopicsForReview,
} from './brimFormat';

const topic = (id: string, label: string, status: BrimTopic['status']): BrimTopic => ({
  id, label, status, matched_chunks: 0, authoritative_chunks: 0, min_chunks: 3,
});

const coverage = (over: Partial<BrimCoverage>): BrimCoverage => ({
  basis: 'keyword_evidence', percent: 0, total: 10, matching: 0, requires_verification: 0, limited: 0, none: 0,
  awaiting_classification: 0, ...over,
});

describe('BRIM format helpers', () => {
  it('formats stored data sizes', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(512)).toBe('512 B');
    expect(formatBytes(1536)).toBe('1.5 KB');
    expect(formatBytes(5 * 1024 ** 2)).toBe('5.0 MB');
    expect(formatBytes(3.25 * 1024 ** 3)).toBe('3.3 GB');
  });

  it('formats counts with the shared plural rules', () => {
    expect(plural(1, 'entry', 'entries')).toBe('1 entry');
    expect(plural(1200, 'entry', 'entries')).toBe((1200).toLocaleString() + ' entries');
  });

  it('labels classification confidence', () => {
    expect(confidenceLabel(0.6)).toBe('High');
    expect(confidenceLabel(0.35)).toBe('Medium');
    expect(confidenceLabel(0.34)).toBe('Low');
    expect(confidenceLabel(null)).toBeNull();
  });

  it('puts the topics that need attention first', () => {
    const sorted = sortTopicsForReview([
      topic('a', 'Alpha', 'matching'),
      topic('b', 'Beta', 'requires_verification'),
      topic('c', 'Gamma', 'none'),
      topic('d', 'Delta', 'limited'),
      topic('e', 'Epsilon', 'none'),
    ]);
    expect(sorted.map((t) => t.label)).toEqual(['Epsilon', 'Gamma', 'Delta', 'Beta', 'Alpha']);
  });

  it('names the four evidence levels without claiming verified coverage', () => {
    expect(TOPIC_STATUS_LABELS).toEqual({
      matching: 'Matching evidence',
      requires_verification: 'Requires verification',
      limited: 'Limited evidence',
      none: 'No matching evidence',
    });
  });

  it('summarises the gaps of a folder', () => {
    expect(coverageGaps(coverage({ none: 3, limited: 1, requires_verification: 2 }))).toBe(
      '3 with no evidence · 1 limited · 2 to verify',
    );
    expect(coverageGaps(coverage({ limited: 1 }))).toBe('1 limited');
    expect(coverageGaps(coverage({ matching: 10 }))).toBe('Every topic has matching evidence');
    expect(coverageGaps(coverage({ total: 0 }))).toBe('No checklist topics'); // checkpoint 4 review L2
  });

  it('says the percentage is of topics, not of evidence (checkpoint 4 review L2)', () => {
    expect(coverageHeadline(coverage({ percent: 72 }))).toBe('72% of topics with matching evidence');
  });

  it('accepts only the eight folder ids (checkpoint 4 review M2)', () => {
    expect(isBrimCategory('cc')).toBe(true);
    expect(isBrimCategory('cross_module')).toBe(true);
    for (const bad of ['foo', '__proto__', 'constructor', 'toString', '', undefined]) expect(isBrimCategory(bad)).toBe(false);
  });

  it('plans a move only when the folder really changes (checkpoint 4 review H1, L3)', () => {
    const doc = (over: Partial<BrimFolderDocument>) => ({ category: 'som', auto_category: 'som', source: 'auto', ...over }) as BrimFolderDocument;
    expect(planMove(doc({}), 'som')).toEqual({ kind: 'none' });
    expect(planMove(doc({}), 'cc')).toEqual({ kind: 'move', category: 'cc' });
    expect(planMove(doc({ category: 'cc', source: 'manual' }), RESET_TO_AUTOMATIC)).toEqual({ kind: 'reset' });
    // Choosing the automatic folder from the list is a reset, so the document is no longer marked Moved.
    expect(planMove(doc({ category: 'cc', source: 'manual' }), 'som')).toEqual({ kind: 'reset' });
    expect(planMove(doc({ category: 'cc', source: 'manual' }), 'fica')).toEqual({ kind: 'move', category: 'fica' });
  });
});
