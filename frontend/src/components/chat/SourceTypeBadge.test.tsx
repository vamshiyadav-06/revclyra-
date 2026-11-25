import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { SourceTypeBadge } from './SourceTypeBadge';

describe('SourceTypeBadge', () => {
  it('labels an answer that no source supports (the last step of knowledge base, web, LLM)', () => {
    const html = renderToStaticMarkup(<SourceTypeBadge sourceType="llm_knowledge" />);
    expect(html).toContain('AI Knowledge (no source found)');
  });

  it('keeps the knowledge base and web labels', () => {
    expect(renderToStaticMarkup(<SourceTypeBadge sourceType="knowledge_base" />)).toContain('SAP Knowledge Base');
    expect(renderToStaticMarkup(<SourceTypeBadge sourceType="web" />)).toContain('SAP Documentation');
  });
});
