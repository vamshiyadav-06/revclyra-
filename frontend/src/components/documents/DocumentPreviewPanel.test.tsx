import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../services/api', () => ({
  apiDownloadGeneratedFile: vi.fn(),
  apiDownloadDocumentPreview: vi.fn(),
  apiFetchDocumentPreview: vi.fn(),
}));

import { DocumentPreviewPanel } from './DocumentPreviewPanel';
import { DocumentWorkspace } from './DocumentWorkspace';
import { PdfViewer } from './PdfViewer';
import { DocumentPreviewContext } from './previewContext';
import { GeneratedFileLink } from '../chat/GeneratedFileLink';
import { makeDoc } from './testDocuments';

const A = 'a'.repeat(32);
const B = 'b'.repeat(32);

const panel = (doc = makeDoc(), documents = [doc]) =>
  renderToStaticMarkup(
    <DocumentPreviewPanel
      document={doc}
      documents={documents}
      onSelect={() => {}}
      onClose={() => {}}
      onRetry={async () => {}}
      renderViewer={(id) => <div data-testid="viewer">{id}</div>}
    />,
  );

describe('document preview panel', () => {
  it('shows the PDF with both downloads and a close button when the preview is ready', () => {
    const html = panel();
    expect(html).toContain('SAP_BRIM_RFP.docx');
    expect(html).toContain('Preview ready · 12 pages');
    expect(html).toContain('Download DOCX');
    expect(html).toContain('Download PDF');
    expect(html).toContain('aria-label="Close preview"');
    expect(html).toContain(`data-testid="viewer">${A}<`);
  });

  it('says the preview is being prepared and keeps the original download available', () => {
    const html = panel(makeDoc({ status: 'processing' }));
    expect(html).toContain('Preparing the preview…');
    expect(html).toContain('You can keep chatting');
    expect(html).not.toContain('data-testid="viewer"');
    expect(html).toMatch(/<button[^>]*>(?:(?!<\/button>).)*Download DOCX/);
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>(?:(?!<\/button>).)*Download PDF/);
  });

  it('shows a failed conversion with its safe message and a retry', () => {
    const html = panel(makeDoc({ status: 'failed' }));
    expect(html).toContain('role="alert"');
    expect(html).toContain('The preview could not be created.');
    expect(html).toContain('Try again');
    expect(html).toMatch(/<svg[^>]*text-error/);
    expect(panel(makeDoc({ status: 'failed', preview: { status: 'failed', page_count: null, error: 'Preview is not available on this server.', can_retry: false } })))
      .not.toContain('Try again');
  });

  it('explains an expired document and disables its downloads', () => {
    const html = panel(makeDoc({ available: false }));
    expect(html).toContain('This document is no longer available.');
    expect(html).toMatch(/<svg[^>]*text-error/);
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>(?:(?!<\/button>).)*Download DOCX/);
  });

  it('shows a file type without a preview as a neutral notice, not an error', () => {
    const html = panel(makeDoc({ preview: { status: 'not_applicable', page_count: null, error: null, can_retry: false } }));
    expect(html).toContain('This file type has no preview.');
    expect(html).toContain('role="status"');
    expect(html).not.toContain('role="alert"');
    expect(html).not.toMatch(/<svg[^>]*text-error/);
  });

  it('switches between the conversation’s documents and leaves out files without a preview', () => {
    const docs = [
      makeDoc({ id: A }),
      makeDoc({ id: B, filename: 'Annex.docx' }),
      makeDoc({ id: 'c'.repeat(32), filename: 'Matrix.xlsx', format: 'xlsx', status: 'not_applicable' }),
    ];
    const html = panel(docs[0], docs);
    expect(html).toContain('<select aria-label="Document"');
    expect(html).toContain('>Annex.docx</option>');
    expect(html).not.toContain('Matrix.xlsx');
  });

  it('offers only one download for a PDF original', () => {
    const html = panel(makeDoc({ format: 'pdf', filename: 'Overview.pdf' }));
    expect(html).toContain('Download PDF');
    expect(html).not.toContain('Download DOCX');
    expect(html.match(/Download PDF/g)).toHaveLength(1);
  });
});

describe('pdf viewer', () => {
  it('starts in a loading state with page navigation and zoom controls', () => {
    const html = renderToStaticMarkup(<PdfViewer fileId={A} fetchPreview={() => new Promise(() => {})} />);
    expect(html).toContain('Loading preview…');
    for (const label of ['Previous page', 'Next page', 'Page number', 'Zoom out', 'Zoom in', 'Fit to width']) {
      expect(html).toContain(`aria-label="${label}"`);
    }
  });
});

describe('workspace', () => {
  it('renders the chat alone until a document is opened, then a resizable panel beside it', () => {
    const closed = renderToStaticMarkup(<DocumentWorkspace chat={<main>chat</main>} panel={null} />);
    expect(closed).toContain('<main>chat</main>');
    expect(closed).not.toContain('role="separator"');

    const open = renderToStaticMarkup(<DocumentWorkspace chat={<main>chat</main>} panel={<p>preview</p>} />);
    expect(open).toContain('<main>chat</main>');
    expect(open).toContain('role="separator"');
    expect(open).toContain('aria-label="Resize document preview"');
    expect(open).toContain('document-preview-pane');
    expect(open).toMatch(/--document-preview-width:\d+px/);
    // Small screens: the panel covers the chat; large screens: it sits beside it.
    expect(open).toContain('fixed inset-0');
    expect(open).toContain('lg:static');
  });
});

describe('document cards in answers', () => {
  const card = (contextDoc?: ReturnType<typeof makeDoc>) =>
    renderToStaticMarkup(
      contextDoc ? (
        <DocumentPreviewContext.Provider value={{ documents: { [contextDoc.id]: contextDoc }, openId: null, openPreview: () => {} }}>
          <GeneratedFileLink fileId={contextDoc.id} filename={contextDoc.filename} />
        </DocumentPreviewContext.Provider>
      ) : (
        <GeneratedFileLink fileId={A} filename="SAP_BRIM_RFP.docx" />
      ),
    );

  it('offers Preview in the chat once the preview is ready', () => {
    const html = card(makeDoc());
    expect(html).toContain('title="Preview SAP_BRIM_RFP.docx"');
    expect(html).toContain('Preview ready · 12 pages');
    expect(html).toContain('Download SAP_BRIM_RFP.docx');
  });

  it('shows that a preview is being prepared', () => {
    const html = card(makeDoc({ status: 'pending' }));
    expect(html).toContain('Preparing preview…');
    expect(html).toContain('Preparing');
  });

  it('stays a plain download outside the chat and for files without a preview', () => {
    expect(card()).not.toContain('Preview');
    expect(card()).toContain('Click to download');
    const sheet = card(makeDoc({ filename: 'Matrix.xlsx', format: 'xlsx', status: 'not_applicable' }));
    expect(sheet).not.toContain('title="Preview');
    expect(sheet).toContain('Click to download');
  });
});
