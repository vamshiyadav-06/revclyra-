import type { AdminOrganisation, OrganisationStatus } from '../../types';

/** Every organisation status the backend knows, in lifecycle order. */
export const ORG_STATUS_ORDER: OrganisationStatus[] = [
  'requested',
  'pending_activation',
  'active',
  'suspended',
  'deactivated',
  'rejected',
];

export type OrganisationCounts = Record<OrganisationStatus, number> & { total: number };

/** Counts organisations per status from the real list (GET /admin/organisations). */
export function countOrganisations(orgs: ReadonlyArray<Pick<AdminOrganisation, 'status'>>): OrganisationCounts {
  const counts = Object.fromEntries(ORG_STATUS_ORDER.map((status) => [status, 0])) as Record<OrganisationStatus, number>;
  for (const org of orgs) {
    if (org.status in counts) counts[org.status] += 1;
  }
  return { ...counts, total: orgs.length };
}

export interface AttentionInput {
  requestedOrganisations?: number | null;
  lockedAccounts?: number | null;
  failedDocuments?: number | null;
  pendingDocuments?: number | null;
}

export interface AttentionItem {
  id: 'requests' | 'lockouts' | 'failed-documents' | 'pending-documents';
  count: number;
  text: string;
  to: string;
  tone: 'brand' | 'danger' | 'warn';
}

const plural = (count: number, one: string, many: string) => (count === 1 ? one : many);

/**
 * Items an administrator should act on, built only from real counts. Unknown counts (null/undefined,
 * e.g. an endpoint failed) and zero counts produce no item: nothing is invented.
 */
export function buildAttentionItems(input: AttentionInput): AttentionItem[] {
  const items: AttentionItem[] = [];
  const { requestedOrganisations, lockedAccounts, failedDocuments, pendingDocuments } = input;
  if (requestedOrganisations) {
    items.push({
      id: 'requests',
      count: requestedOrganisations,
      text: `${requestedOrganisations} organisation ${plural(requestedOrganisations, 'request', 'requests')} awaiting approval`,
      to: '/admin/organisations?status=requested',
      tone: 'brand',
    });
  }
  if (lockedAccounts) {
    items.push({
      id: 'lockouts',
      count: lockedAccounts,
      text: `${lockedAccounts} locked ${plural(lockedAccounts, 'account needs', 'accounts need')} a one-time key`,
      to: '/admin/lockouts',
      tone: 'danger',
    });
  }
  if (failedDocuments) {
    items.push({
      id: 'failed-documents',
      count: failedDocuments,
      text: `${failedDocuments} ${plural(failedDocuments, 'document', 'documents')} failed processing`,
      to: '/admin/documents',
      tone: 'danger',
    });
  }
  if (pendingDocuments) {
    items.push({
      id: 'pending-documents',
      count: pendingDocuments,
      text: `${pendingDocuments} ${plural(pendingDocuments, 'document is', 'documents are')} waiting to be processed`,
      to: '/admin/documents',
      tone: 'warn',
    });
  }
  return items;
}
