import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { DocumentQuestionnaire } from './DocumentQuestionnaire';
import { rfpDiscoveryPreviewSession } from './documentDiscoveryPreview';

const noop = () => {};

describe('RFP questionnaire review', () => {
  it('labels attachment-derived requirements and preserves evidence in the review screen', () => {
    const session = rfpDiscoveryPreviewSession();
    session.status = 'requirements_review';
    session.questions = [];
    session.requirements = {
      organization_industry: {
        value: 'Telecommunications',
        source: 'attachment',
        confirmation: 'explicit',
        confidence: 0.95,
        evidence: 'The customer operates a telecommunications service.',
      },
    };
    const html = renderToStaticMarkup(<DocumentQuestionnaire session={session} onChange={noop}
      onGenerate={noop} onRegenerateSection={noop} />);
    expect(html).toContain('Document detected');
    expect(html).toContain('The customer operates a telecommunications service.');
  });

  it('offers a scale and an explicit unit for a usage quantity', () => {
    const session = rfpDiscoveryPreviewSession();
    session.questions = [{ ...session.questions[0], requirement_key: 'daily_usage_events',
      title: 'Daily usage-event volume', input_type: 'number', required: false, options: [] }];
    const html = renderToStaticMarkup(<DocumentQuestionnaire session={session} onChange={noop}
      onGenerate={noop} onRegenerateSection={noop} />);
    expect(html).toContain('aria-label="Scale"');
    expect(html).toContain('aria-label="Unit"');
    expect(html).toContain('Unit to confirm');
    expect(html).toContain('events per day');
  });

  it('shows draft status and the traceability result in the review panel', () => {
    const session = rfpDiscoveryPreviewSession();
    session.status = 'completed';
    session.quality_report = { internal_consistency: { status: 'not_executed' } };
    session.traceability_matrix = [{ requirement_id: 'REQ-DAILY-USAGE-EVENTS', approved_requirement: '2',
      section_id: 'performance', document_section: 'Performance', coverage_status: 'requires_clarification' }];
    const html = renderToStaticMarkup(<DocumentQuestionnaire session={session} onChange={noop}
      onGenerate={noop} onRegenerateSection={noop} />);
    expect(html).toContain('RFP draft ready for review');
    expect(html).toContain('not executed');
    expect(html).toContain('requires clarification');
  });
});
