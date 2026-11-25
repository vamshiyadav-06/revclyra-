import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import type {
  BrimCategoryId,
  BrimCategorySummary,
  BrimCoverage,
  BrimFolder,
  BrimFolderDocument,
  BrimSummary,
  BrimTopic,
} from '../../services/api';
import { AdminBrimPage } from './AdminBrimPage';
import { AdminBrimFolderPage } from './AdminBrimFolderPage';

const IDS: BrimCategoryId[] = ['som', 'cc', 'ci', 'fica', 'cm', 'rar', 'cross_module', 'unclassified'];
const NAMES: Record<BrimCategoryId, string> = {
  som: 'SOM: Subscription Order Management',
  cc: 'CC: Convergent Charging',
  ci: 'CI: Convergent Invoicing',
  fica: 'FI-CA: Contract Accounts Receivable & Payable',
  cm: 'CM: Convergent Mediation',
  rar: 'RAR: Revenue Accounting & Reporting',
  cross_module: 'Cross-Module Integration',
  unclassified: 'Unclassified Documents',
};

const coverage = (over: Partial<BrimCoverage> = {}): BrimCoverage => ({
  basis: 'keyword_evidence', percent: 0, total: 12, matching: 0, requires_verification: 0, limited: 0, none: 12,
  awaiting_classification: 0, ...over,
});

const stats = { documents: 2, pages: 40, chunks: 120, size_bytes: 2048, awaiting_classification: 0, failed: 0 };

const category = (id: BrimCategoryId, over: Partial<BrimCategorySummary> = {}): BrimCategorySummary => ({
  id, name: NAMES[id], ...stats, coverage: id === 'unclassified' ? null : coverage(), ...over,
});

const summary = (over: Partial<BrimSummary> = {}): BrimSummary => ({
  categories: IDS.map((id) =>
    id === 'som'
      ? category(id, { coverage: coverage({ percent: 72, matching: 9, none: 3, limited: 1, requires_verification: 0, total: 13 }) })
      : id === 'unclassified'
        ? category(id, { documents: 5 })
        : category(id),
  ),
  totals: { ...stats, documents: 21, preliminary_coverage_percent: 41 },
  classifier_version: '3', taxonomy_version: '2', last_classified_at: '2026-11-24T10:00:00+00:00',
  reclassify_running: false, queued: 0, ...over,
});

const renderSummary = (initial: NonNullable<Parameters<typeof AdminBrimPage>[0]>['initial']) =>
  renderToStaticMarkup(
    <MemoryRouter initialEntries={['/admin/brim']}>
      <AdminBrimPage initial={initial} />
    </MemoryRouter>,
  );

const hrefs = (html: string) => [...html.matchAll(/<a\b[^>]*href="([^"]*)"/g)].map(([, href]) => href);
const NO_COVERAGE_CLAIM = /\bcovered\b|\bcomplete coverage\b|\bfully covered\b/i;

describe('BRIM overview page', () => {
  const html = renderSummary({ status: 'ready', data: summary() });

  it('lists the eight folders in order, each linking to its page', () => {
    const folderLinks = hrefs(html).filter((href) => href.startsWith('/admin/brim/'));
    expect(folderLinks).toEqual(IDS.map((id) => `/admin/brim/${id}`));
    for (const id of IDS) expect(html).toContain(NAMES[id].replace('&', '&amp;'));
  });

  it('shows preliminary topic coverage, labelled as keyword evidence', () => {
    expect(html).toContain('Preliminary Topic Coverage');
    expect(html).toContain('Keyword evidence, not verified knowledge');
    expect(html).toContain('72% of topics with matching evidence');
    expect(html).toContain('3 with no evidence · 1 limited');
    expect(html).not.toMatch(NO_COVERAGE_CLAIM);
  });

  it('shows Unclassified as documents needing review, without a coverage figure', () => {
    expect(html).toContain('5 need review');
  });

  it('shows the totals strip', () => {
    expect(html).toContain('Documents');
    expect(html).toContain('41%');
    expect(html).toContain('2.0 KB');
  });

  it('reports documents awaiting classification', () => {
    const waiting = renderSummary({ status: 'ready', data: summary({ totals: { ...stats, awaiting_classification: 2, preliminary_coverage_percent: 0 } }) });
    expect(waiting).toContain('2 documents awaiting classification');
  });

  it('shows a running reclassification and disables the button', () => {
    const running = renderSummary({ status: 'ready', data: summary({ reclassify_running: true, queued: 7 }) });
    expect(running).toContain('Reclassification running');
    expect(running).toContain('7 queued');
    expect(running).toMatch(/<button[^>]*disabled=""[^>]*>[^<]*(<svg[\s\S]*?<\/svg>)?\s*Reclassify all/);
  });

  it('keeps changing counts out of the live region, so polls are not re-announced (checkpoint 4 review M5)', () => {
    const running = renderSummary({ status: 'ready', data: summary({ reclassify_running: true, queued: 7 }) });
    const live = [...running.matchAll(/<[^>]*role="status"[^>]*>([\s\S]*?)<\/p>/g)].map(([, inner]) => inner.replace(/<[^>]+>/g, ''));
    expect(live.length).toBeGreaterThan(0);
    for (const text of live) expect(text).not.toMatch(/\d/);
  });

  it('names the tile Preliminary Topic Coverage (checkpoint 4 review L2)', () => {
    expect(html).toMatch(/adm-tile-label">Preliminary Topic Coverage</);
  });

  it('shows a loading skeleton before data arrives', () => {
    expect(renderSummary(undefined)).toContain('adm-skeleton');
  });

  it('shows the error with a Retry button', () => {
    const failed = renderSummary({ status: 'error', message: 'Could not load BRIM knowledge.' });
    expect(failed).toContain('Could not load BRIM knowledge.');
    expect(failed).toContain('Retry');
  });
});

// ---- folder page ----

const topic = (id: string, label: string, status: BrimTopic['status'], matched = 0): BrimTopic => ({
  id, label, status, matched_chunks: matched, authoritative_chunks: status === 'matching' ? matched : 0, min_chunks: 3,
});

const doc = (over: Partial<BrimFolderDocument> = {}): BrimFolderDocument => ({
  id: 'd1', title: 'SOM Master Guide', filename: 'som_guide.pdf', status: 'completed', pages: 10, chunks: 30,
  size_bytes: 4096, source_tier: 'official_sap', category: 'som', auto_category: 'som', reason: 'classified',
  confidence: 0.72, source: 'auto', state: 'classified', last_error: null, awaiting_classification: false,
  duplicate_of: null, classified_at: '2026-11-24T10:00:00+00:00', secondary_modules: [], ...over,
});

const folder = (over: Partial<BrimFolder> = {}): BrimFolder => ({
  id: 'som', name: NAMES.som, pages: 10, chunks: 30, size_bytes: 4096, awaiting_classification: 0, failed: 0,
  coverage: coverage({ percent: 25, matching: 1, requires_verification: 1, limited: 1, none: 1, total: 4 }),
  topics: [
    topic('som.a', 'Provider contract', 'matching', 12),
    topic('som.b', 'Master agreement', 'requires_verification', 4),
    topic('som.c', 'Change processes', 'limited', 1),
    topic('som.d', 'Technical resources', 'none'),
  ],
  documents: [doc()],
  classifier_version: '3', taxonomy_version: '2', reclassify_running: false, queued: 0, ...over,
});

const renderFolder = (path: string, initial: NonNullable<Parameters<typeof AdminBrimFolderPage>[0]>['initial']) =>
  renderToStaticMarkup(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/admin/brim/:category" element={<AdminBrimFolderPage initial={initial} />} />
      </Routes>
    </MemoryRouter>,
  );

describe('BRIM folder page', () => {
  it('links back to the BRIM overview', () => {
    const html = renderFolder('/admin/brim/som', { status: 'ready', data: folder() });
    expect(hrefs(html)).toContain('/admin/brim');
  });

  it('lists topics needing evidence first, with the four evidence levels', () => {
    const html = renderFolder('/admin/brim/som', { status: 'ready', data: folder() });
    const order = ['Technical resources', 'Change processes', 'Master agreement', 'Provider contract'].map((l) => html.indexOf(l));
    expect(order.every((i) => i > 0)).toBe(true);
    expect([...order].sort((a, b) => a - b)).toEqual(order);
    for (const label of ['No matching evidence', 'Limited evidence', 'Requires verification', 'Matching evidence']) {
      expect(html).toContain(label);
    }
    expect(html).toContain('Keyword evidence, not verified knowledge');
    expect(html).not.toMatch(NO_COVERAGE_CLAIM);
  });

  it('marks a manually moved document and offers a reset', () => {
    const html = renderFolder('/admin/brim/cc', {
      status: 'ready',
      data: folder({ id: 'cc', name: NAMES.cc, documents: [doc({ category: 'cc', source: 'manual', auto_category: 'som' })] }),
    });
    expect(html).toContain('Moved');
    expect(html).toContain('Reset to automatic (SOM: Subscription Order Management)');
    expect(html).toContain('aria-label="Folder for SOM Master Guide"');
  });

  it('moves only with an explicit button, never while arrowing through the list (checkpoint 4 review H1)', () => {
    const html = renderFolder('/admin/brim/som', { status: 'ready', data: folder() });
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*aria-label="Move SOM Master Guide to the selected folder"[^>]*>/);
  });

  it('makes the Documents heading a focus target for after a move (checkpoint 4 review M4)', () => {
    const html = renderFolder('/admin/brim/som', { status: 'ready', data: folder() });
    expect(html).toMatch(/<h2[^>]*id="brim-docs-title"[^>]*tabindex="-1"|<h2[^>]*tabindex="-1"[^>]*id="brim-docs-title"/);
  });

  it('redirects unknown folder ids instead of failing (checkpoint 4 review M2)', () => {
    for (const path of ['/admin/brim/foo', '/admin/brim/__proto__', '/admin/brim/constructor']) {
      const html = renderFolder(path, undefined);
      expect(html).not.toContain('BRIM folder');
      expect(html).not.toContain('adm-card');
    }
  });

  it('shows secondary modules, duplicates, waiting and failed documents', () => {
    const html = renderFolder('/admin/brim/som', {
      status: 'ready',
      data: folder({
        documents: [
          doc({ id: 'a', title: 'A', secondary_modules: ['CC', 'FI-CA'] }),
          doc({ id: 'b', title: 'B', duplicate_of: 'a' }),
          doc({ id: 'c', title: 'C', awaiting_classification: true, confidence: null }),
          doc({ id: 'd', title: 'D', state: 'failed', last_error: 'RuntimeError' }),
        ],
      }),
    });
    expect(html).toContain('Also: CC, FI-CA');
    expect(html).toContain('Duplicate');
    expect(html).toContain('Awaiting classification');
    expect(html).toContain('Classification failed');
    expect(html).toContain('High');
  });

  it('sends not-chunked documents in Unclassified to the Documents page, without a topic list', () => {
    const html = renderFolder('/admin/brim/unclassified', {
      status: 'ready',
      data: folder({
        id: 'unclassified', name: NAMES.unclassified, coverage: null, topics: [],
        documents: [doc({ category: 'unclassified', reason: 'not_chunked', status: 'failed', chunks: 0, confidence: null })],
      }),
    });
    expect(html).toContain('Not chunked');
    expect(hrefs(html)).toContain('/admin/documents');
    expect(html).not.toContain('Preliminary Topic Coverage');
    // Not-chunked documents always show in Unclassified, so moving them would do nothing (checkpoint 4 review M3).
    expect(html).toMatch(/<select[^>]*disabled=""[^>]*aria-label="Folder for SOM Master Guide"|<select[^>]*aria-label="Folder for SOM Master Guide"[^>]*disabled=""/);
  });

  it('renders an empty folder with its full checklist', () => {
    const html = renderFolder('/admin/brim/cm', {
      status: 'ready',
      data: folder({
        id: 'cm', name: NAMES.cm, documents: [], pages: 0, chunks: 0, size_bytes: 0,
        coverage: coverage({ total: 2, none: 2 }),
        topics: [topic('cm.a', 'Convergent Mediation', 'none'), topic('cm.b', 'Deduplication', 'none')],
      }),
    });
    expect(html).toContain('No documents in this folder yet.');
    expect(html.match(/No matching evidence/g)?.length).toBeGreaterThanOrEqual(2);
    expect(html).toContain('0% of topics with matching evidence');
  });

  it('shows the error with a Retry button', () => {
    const html = renderFolder('/admin/brim/som', { status: 'error', message: 'Unknown BRIM folder.' });
    expect(html).toContain('Unknown BRIM folder.');
    expect(html).toContain('Retry');
  });
});
