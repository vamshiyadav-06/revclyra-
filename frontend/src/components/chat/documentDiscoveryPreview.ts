import type { DiscoverySession } from '../../services/api';

/** Deliberate local-only fixture for ?previewRfpDiscovery=1; never used in production builds. */
export const rfpDiscoveryPreviewSession = (): DiscoverySession => ({
  id: 'local-rfp-preview',
  chat_id: 'local-preview-chat',
  message_id: null,
  document_type: 'rfp',
  initial_request: 'Create an RFP for a telecommunications billing transformation.',
  status: 'awaiting_user_input',
  requirements: {
    organization_industry: { value: 'Telecommunications', source: 'preview_fixture', confirmation: 'explicit', confidence: 1 },
    volumes: { value: '2 million subscribers', source: 'preview_fixture', confirmation: 'explicit', confidence: 1 },
    integrations: { value: 'Salesforce', source: 'preview_fixture', confirmation: 'explicit', confidence: 1 },
    timeline: { value: '12 months', source: 'preview_fixture', confirmation: 'explicit', confidence: 1 },
  },
  assumptions: [],
  ambiguities: [],
  conflicts: [],
  questions: [
    { id: 'preview.deployment', requirement_key: 'deployment', category: 'Deployment architecture', title: 'Deployment model', text: 'Which deployment model should the RFP request?', description: 'Choose the hosting approach vendors should address.', input_type: 'single_select', required: true, allow_custom: true, options: ['SAP S/4HANA Private Cloud', 'Customer-managed cloud', 'On premise', 'Hybrid', 'Other (Specify)'] },
    { id: 'preview.landscape', requirement_key: 'sap_landscape', category: 'Existing SAP landscape', title: 'Existing SAP landscape', text: 'What SAP landscape is in place today?', description: 'Include products and versions if known.', input_type: 'long_text', required: true, allow_custom: true },
    { id: 'preview.migration', requirement_key: 'migration', category: 'Data migration', title: 'Data migration', text: 'What should vendors include for data migration?', input_type: 'long_text', required: false, allow_custom: true },
  ],
  answers: {},
  unresolved_critical: ['deployment', 'sap_landscape'],
  version: 1,
  generation_sections: [],
  traceability_matrix: [],
});
