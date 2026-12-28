import type { KnowledgeUpdateSummary } from './api';

export interface BulkUpdateResult {
  done: number;
  failed: { ref: string; error: string }[];
}

/**
 * Runs one existing endpoint call per update, one after the other, so the server checks and audits each update on its
 * own and one failure does not stop the rest.
 */
export const forEachKnowledgeUpdate = async <T extends Pick<KnowledgeUpdateSummary, 'ref'>>(
  updates: T[],
  action: (update: T) => Promise<unknown>,
): Promise<BulkUpdateResult> => {
  const result: BulkUpdateResult = { done: 0, failed: [] };
  for (const update of updates) {
    try {
      await action(update);
      result.done += 1;
    } catch (err) {
      result.failed.push({ ref: update.ref, error: err instanceof Error ? err.message : 'The request failed.' });
    }
  }
  return result;
};
