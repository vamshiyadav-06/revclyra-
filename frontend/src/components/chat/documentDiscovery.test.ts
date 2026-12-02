import { describe, expect, it } from 'vitest';
import { approvedRfpPrompt, discoveryBatchIdentity, isRfpCreationRequest, normalizeDiscoveryOptions } from './documentDiscovery';
import { rfpDiscoveryPreviewSession } from './documentDiscoveryPreview';

describe('document discovery intent and approval prompt', () => {
  it('normalizes duplicate special option aliases while preserving meaningful choices', () => {
    expect(normalizeDiscoveryOptions(['Prepaid', 'Other (Specify)', 'Not decided', 'Other', 'Undecided', 'Not applicable', 'N/A']))
      .toEqual(['Prepaid', 'Other', 'Not decided', 'Not applicable']);
  });

  it('keeps questionnaire progress for same-batch refreshes and resets only for a new batch', () => {
    expect(discoveryBatchIdentity('session-1', 'batch-1', 2)).toBe(discoveryBatchIdentity('session-1', 'batch-1', 3));
    expect(discoveryBatchIdentity('session-1', 'batch-2', 3)).not.toBe(discoveryBatchIdentity('session-1', 'batch-1', 3));
  });
  it.each([
    'Create an SAP BRIM RFP',
    'Create an SAP BRIM RFP for a telecommunications company migrating from SAP ECC to improve revenue recognition. The approved scope is Convergent Charging, Convergent Invoicing, and FI-CA. Migrate only the last 12 months of historical data. The project schedule and go-live date are undecided. The daily usage-event volume was entered as “2,” and the unit and scale still need confirmation. Require 99.9% availability and data migration scripts with execution and reconciliation logs.',
    'Please prepare a request for proposal for subscriptions',
    'Draft a vendor RFP for Convergent Invoicing',
  ])('routes document creation intent: %s', (text) => expect(isRfpCreationRequest(text)).toBe(true));

  it.each(['What is an RFP?', 'How do I draft an RFP?', 'Can you explain how to create an RFP?']) (
    'keeps general RFP questions in normal chat: %s', (text) => expect(isRfpCreationRequest(text)).toBe(false));

  it('includes the approved requirement snapshot and original request in the generation prompt', () => {
    const prompt = approvedRfpPrompt({ brim_modules: { value: ['CI', 'FI-CA'] } }, 'RFP for telecom');
    expect(prompt).toContain('brim modules: CI,FI-CA');
    expect(prompt).toContain('Original request:\nRFP for telecom');
    expect(prompt).toContain('Do not invent customer facts');
  });

  it('uses a clearly labeled local fixture containing only unresolved questions', () => {
    const preview = rfpDiscoveryPreviewSession();
    expect(preview.id).toBe('local-rfp-preview');
    expect(preview.requirements.organization_industry.value).toBe('Telecommunications');
    expect(preview.questions.map((question) => question.requirement_key)).toEqual(['deployment', 'sap_landscape', 'migration']);
    expect(preview.questions.some((question) => question.requirement_key === 'integrations')).toBe(false);
  });
});
