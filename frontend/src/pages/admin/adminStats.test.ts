import { describe, expect, it } from 'vitest';
import { ORG_STATUS_ORDER, buildAttentionItems, countOrganisations } from './adminStats';
import type { OrganisationStatus } from '../../types';

const orgs = (...statuses: OrganisationStatus[]) => statuses.map((status) => ({ status }));

describe('countOrganisations', () => {
  it('counts every status and the total from the real list', () => {
    const counts = countOrganisations(orgs('active', 'active', 'requested', 'suspended', 'rejected', 'deactivated', 'pending_activation'));
    expect(counts).toEqual({
      requested: 1,
      pending_activation: 1,
      active: 2,
      suspended: 1,
      deactivated: 1,
      rejected: 1,
      total: 7,
    });
  });

  it('returns zeros for an empty list', () => {
    const counts = countOrganisations([]);
    expect(counts.total).toBe(0);
    for (const status of ORG_STATUS_ORDER) expect(counts[status]).toBe(0);
  });
});

describe('buildAttentionItems', () => {
  it('produces nothing for zero or unknown counts (no invented notifications)', () => {
    expect(buildAttentionItems({})).toEqual([]);
    expect(buildAttentionItems({ requestedOrganisations: 0, lockedAccounts: null, failedDocuments: undefined, pendingDocuments: 0 })).toEqual([]);
  });

  it('links each item to the page where it can be handled, with correct wording', () => {
    const items = buildAttentionItems({ requestedOrganisations: 2, lockedAccounts: 1, failedDocuments: 1, pendingDocuments: 3 });
    expect(items.map((item) => [item.id, item.count, item.to, item.text])).toEqual([
      ['requests', 2, '/admin/organisations?status=requested', '2 organisation requests awaiting approval'],
      ['lockouts', 1, '/admin/lockouts', '1 locked account needs a one-time key'],
      ['failed-documents', 1, '/admin/documents', '1 document failed processing'],
      ['pending-documents', 3, '/admin/documents', '3 documents are waiting to be processed'],
    ]);
  });
});
