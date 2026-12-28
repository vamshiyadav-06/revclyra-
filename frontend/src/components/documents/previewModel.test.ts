import { describe, expect, it } from 'vitest';
import {
  CHAT_MIN_WIDTH, MAX_ZOOM, MIN_ZOOM, PANEL_MIN_WIDTH, clampPage, clampPanelWidth, defaultPanelWidth, fitWidthScale,
  isPreviewable, linkedDocumentIds, originalDownloadLabel, pageInView, previewPdfName, previewStatusText, zoomIn, zoomOut,
} from './previewModel';
import { makeDoc } from './testDocuments';

const A = 'a'.repeat(32);
const B = 'b'.repeat(32);

describe('linked documents', () => {
  it('reads generated-file links from assistant answers only, in order, without duplicates', () => {
    const messages = [
      { role: 'user' as const, content: `[x](/generated-files/${B})` },
      { role: 'assistant' as const, content: `I've created it.\n\n[RFP.docx](/generated-files/${A})\n\n[RFP.xlsx](/generated-files/${B})` },
      { role: 'assistant' as const, content: `Again [RFP.docx](/generated-files/${A}) and [evil](https://x.example/generated-files/${'c'.repeat(32)})` },
    ];
    expect(linkedDocumentIds(messages)).toEqual([A, B]);
  });
});

describe('preview status', () => {
  it('describes each state for the document card and panel', () => {
    expect(previewStatusText(makeDoc({ status: 'pending' }))).toBe('Preparing preview…');
    expect(previewStatusText(makeDoc({ status: 'processing' }))).toBe('Preparing preview…');
    expect(previewStatusText(makeDoc())).toBe('Preview ready · 12 pages');
    expect(previewStatusText(makeDoc({ status: 'failed' }))).toBe('Preview unavailable');
    expect(previewStatusText(makeDoc({ available: false }))).toBe('No longer available');
    expect(isPreviewable(makeDoc({ status: 'not_applicable', format: 'xlsx' }))).toBe(false);
  });

  it('names the downloads after the original', () => {
    expect(previewPdfName('SAP_BRIM_RFP.docx')).toBe('SAP_BRIM_RFP.pdf');
    expect(previewPdfName('.docx')).toBe('document.pdf');
    expect(originalDownloadLabel({ format: 'docx' })).toBe('Download DOCX');
    expect(originalDownloadLabel({ format: 'pdf' })).toBe('Download PDF');
  });
});

describe('zoom and pages', () => {
  it('steps through the zoom levels within the limits', () => {
    expect(zoomIn(1)).toBe(1.1);
    expect(zoomOut(1)).toBe(0.9);
    expect(zoomIn(1.03)).toBe(1.1);
    expect(zoomOut(1.03)).toBe(1);
    expect(zoomIn(MAX_ZOOM)).toBe(MAX_ZOOM);
    expect(zoomOut(MIN_ZOOM)).toBe(MIN_ZOOM);
  });

  it('fits the widest page to the panel width', () => {
    expect(fitWidthScale(644, [612, 595])).toBeCloseTo(1, 5);
    expect(fitWidthScale(338, [612])).toBeCloseTo(0.5, 5);
    expect(fitWidthScale(100, [612])).toBe(MIN_ZOOM);
    expect(fitWidthScale(0, [612])).toBe(1);
  });

  it('knows which page is in view and keeps page numbers in range', () => {
    const tops = [16, 820, 1624, 2428];
    expect(pageInView(tops, 0, 900)).toBe(1);
    expect(pageInView(tops, 600, 900)).toBe(2);
    expect(pageInView(tops, 2400, 900)).toBe(4);
    expect(clampPage(0, 4)).toBe(1);
    expect(clampPage(9, 4)).toBe(4);
    expect(clampPage(Number('x'), 4)).toBe(1);
  });
});

describe('panel width', () => {
  it('keeps room for the chat and a usable panel', () => {
    expect(clampPanelWidth(100, 1400)).toBe(PANEL_MIN_WIDTH);
    expect(clampPanelWidth(5000, 1400)).toBe(1400 - CHAT_MIN_WIDTH);
    expect(clampPanelWidth(600, 1400)).toBe(600);
    expect(defaultPanelWidth(1400)).toBe(630);
    expect(clampPanelWidth(600, 500)).toBe(PANEL_MIN_WIDTH);
  });
});
