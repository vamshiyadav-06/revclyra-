import { describe, expect, it } from 'vitest';
import { approvedRfpPrompt, discoveryBatchIdentity, isRefusedRfpIntent, isRfpChangeRequest, isRfpCreationRequest, isRfpModificationRequest, needsRfpIntentCheck, normalizeDiscoveryOptions } from './documentDiscovery';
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
    'Create an RFP using the attached document',
    'Prepare a proposal from this customer requirements document',
    'Draft an implementation proposal',
    'I need a professional SAP BRIM Request for Proposal for a telecom company implementing subscription and usage-based billing.',
    'We want an RFP for convergent invoicing',
    'I’d like a new SAP BRIM RFP',
  ])('routes document creation intent: %s', (text) => expect(isRfpCreationRequest(text)).toBe(true));

  it.each([
    'Modify this RFP',
    'Update the existing proposal',
    'Revise the SAP BRIM RFP',
    'Change the scope in this RFP',
  ])('routes existing-document modification intent separately: %s', (text) => {
    expect(isRfpModificationRequest(text)).toBe(true);
    expect(isRfpCreationRequest(text)).toBe(false);
  });

  it.each([
    'What is an RFP?',
    'How do I draft an RFP?',
    'Can you explain how to create an RFP?',
    'Summarize this document',
    'Explain page 5',
    'What is this document about?',
    'Extract key points',
    'I need an explanation of an RFP',
    'I need a checklist for an RFP',
    'Do I need an RFP for SAP BRIM?',
  ]) (
    'keeps general RFP questions in normal chat: %s', (text) => expect(isRfpCreationRequest(text)).toBe(false));

  // Mirrors the phrase lists of backend/tests/test_rfp_intent_classifier.py, so the page and the API agree on which
  // messages the rules decide and which go to the API's LLM intent classifier.
  it.each([
    'I need a professional SAP BRIM Request for Proposal.',
    'We are looking to create an SAP BRIM RFP.',
    'Help me prepare an SAP BRIM implementation proposal.',
    "We'd like an implementation proposal for SAP BRIM.",
    'Draft a request for proposal for Convergent Invoicing',
  ])('opens the questionnaire on the rules alone: %s', (text) => {
    expect(isRfpCreationRequest(text)).toBe(true);
    expect(needsRfpIntentCheck(text)).toBe(false);
  });

  it.each([
    'We need procurement documentation for an SAP BRIM implementation.',
    'I have to send an RFP to implementation vendors.',
    'Our company wants to invite implementation partners.',
    'Can you help us create tender documents for SAP BRIM?',
    'We need an SAP BRIM implementation partner and require an RFP.',
    'I want to issue an RFP for an SAP BRIM project.',
    'Our CFO asked me to put together an RFP for SAP BRIM.',
    "We're going to market for an SAP BRIM system integrator.",
    'Time to go out to tender for our convergent billing project.',
    'Kick off an RFP for SAP BRIM subscription billing.',
    'We plan to run a vendor selection for SAP BRIM.',
    "Let's start the RFP for our telecom billing transformation.",
    "I'm tasked with sourcing an SAP BRIM implementation partner.",
    'We need bids from SAP partners for a BRIM rollout.',
    'Please put together a request for proposal for Convergent Charging.',
    'Our procurement team needs an RFP for SAP BRIM.',
    'I must invite vendors to bid on our SAP BRIM implementation.',
    'We want to select an implementation partner for SAP BRIM through a formal RFP.',
    'Start an RFP',
    'Help me write a tender for SAP BRIM',
    'We need a statement of work and RFP for BRIM vendors',
  ])('asks the API intent classifier when the rules cannot tell: %s', (text) => {
    expect(isRfpCreationRequest(text)).toBe(false);
    expect(isRefusedRfpIntent(text)).toBe(false);
    expect(needsRfpIntentCheck(text)).toBe(true);
  });

  it.each([
    'Explain what an RFP is.',
    'What does Request for Proposal mean?',
    'Show me an SAP BRIM RFP template.',
    'Review this attached RFP.',
    'Update this existing RFP.',
    'Compare two RFP documents.',
    'Do I need an RFP?',
    'Give me an RFP checklist.',
    'Give me an example of an RFP',
    'Summarize the attached proposal',
    'What should an RFP for SAP BRIM contain?',
    'Can you explain the RFP evaluation criteria?',
    'Tell me about SAP BRIM partners',
    'List the main SAP BRIM vendors',
    'Is SAP a vendor of billing software?',
    'Check my RFP for gaps',
    'What are RFP best practices?',
    'Translate this RFP into German',
    'Our RFP is due tomorrow, what sections are usually late?',
    'Describe the tender process',
    'Show me RFP examples',
    'Who are the top SAP BRIM implementation partners?',
    'Rate this proposal',
    'Fix the typo in the attached RFP',
  ])('keeps questions, existing documents and templates out of the questionnaire: %s', (text) => {
    expect(isRefusedRfpIntent(text)).toBe(true);
    expect(isRfpCreationRequest(text)).toBe(false);
    expect(needsRfpIntentCheck(text)).toBe(false);
  });

  it.each([
    'How does Convergent Invoicing post to FI-CA?',
    'Hello',
    'Write a summary of SAP BRIM convergent charging',
    'I need help with dunning configuration in FI-CA',
    'Create a test plan for our billing migration',
  ])('never asks the classifier about a message without procurement words: %s', (text) => {
    expect(isRfpCreationRequest(text)).toBe(false);
    expect(needsRfpIntentCheck(text)).toBe(false);
  });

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

describe('routing between the three RFP workflows (same phrases as backend/tests/test_rfp_intent.py)', () => {
  it.each([
    'I have uploaded an existing RFP. Please correct the incomplete requirements, improve the technical sections, add missing acceptance criteria and return the modified RFP.',
    'Review the attached RFP and generate an improved version',
    'Improve this RFP and return the revised document',
    'Rewrite the uploaded RFP to fix the gaps',
    'Create an updated version of the attached RFP',
    'Prepare a corrected RFP from the uploaded draft',
    'Please review my RFP, remove duplicates and complete the missing sections',
    'Modify this RFP by adding FI-CA',
    'Can you improve the attached RFP and send it back?',
    'Fix the contradictions in our RFP',
    'Identify the gaps in the attached RFP and add the missing acceptance criteria',
    'I need the attached RFP corrected and completed',
    'Update the existing document with the new go-live date of 1 March 2027',
    'Make the uploaded RFP more complete and remove repeated requirements',
    'Clean up the attached proposal and harmonise the requirement numbering',
    'Take the uploaded tender document and strengthen the security section',
    'What is missing from the attached RFP? Please add it and return the full RFP.',
    'Give me a revised copy of this RFP with the duplicates removed',
  ])('a change to an existing RFP goes to the chat, which modifies it: %s', (text) => {
    expect(isRfpChangeRequest(text)).toBe(true);
    expect(isRfpCreationRequest(text)).toBe(false);
  });

  it.each([
    'Create an RFP for our SAP BRIM implementation',
    'Generate an RFP based on the attached business requirements document',
    'Use the uploaded project brief to prepare a request for proposal',
    'Generate an RFP from the attached BRD and add our proposal evaluation criteria',
    'Draft the RFP and add a section on testing',
    'Create a request for proposal from the attached requirements specification and include data migration',
    'Generate a new RFP',
  ])('a new RFP request opens the questionnaire: %s', (text) => {
    expect(isRfpChangeRequest(text)).toBe(false);
    expect(isRfpCreationRequest(text)).toBe(true);
  });

  it.each([
    'What should I add to this proposal?',
    'What should I improve in the attached RFP?',
    'Is the attached RFP complete?',
    'Can you tell me what to improve in this RFP?',
    'Suggest improvements for the attached RFP',
    'List the gaps in my RFP',
    'How do I fix the duplicate requirements in this RFP?',
    'Review the attached RFP and tell me what is missing',
    'Explain the evaluation criteria in this RFP',
  ])('a question about an RFP is answered, not applied: %s', (text) => {
    expect(isRfpChangeRequest(text)).toBe(false);
    expect(isRfpCreationRequest(text)).toBe(false);
  });
});
