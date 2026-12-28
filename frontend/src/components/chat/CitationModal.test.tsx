import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { CitationModal } from './CitationModal';

const citation = {
  document: '01_Internal_Tables.md',
  page: 4,
  section: 'Creating Internal Tables and Types',
  score: 0.77,
  snippet: 'The following code snippets contain various internal table declarations.',
};

describe('CitationModal source links', () => {
  it('links a crawled GitHub citation to its original file', () => {
    const url = 'https://github.com/SAP-samples/abap-cheat-sheets/blob/main/01_Internal_Tables.md';
    const html = renderToStaticMarkup(<CitationModal isOpen onClose={() => undefined} citations={[{ ...citation, source_url: url }]} />);
    expect(html).toContain(`href="${url}"`);
    expect(html).toContain('github.com/SAP-samples/abap-cheat-sheets/blob/main/01_Internal_Tables.md');
    expect(html).toContain('rel="noopener noreferrer"');
  });

  it('shows no link for uploaded documents or non-https URLs', () => {
    const plain = renderToStaticMarkup(<CitationModal isOpen onClose={() => undefined} citations={[citation]} />);
    const unsafe = renderToStaticMarkup(
      <CitationModal isOpen onClose={() => undefined} citations={[{ ...citation, source_url: 'javascript:alert(1)' }]} />,
    );
    expect(plain).not.toContain('github.com');
    expect(unsafe).not.toContain('javascript:');
  });
});
