import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { GhJobProgress, GhOverview, GhRepository } from '../../services/api';
import { AdminGithubIngestionPage } from './AdminGithubIngestionPage';
import { jobMetrics, parseUrlList, skipLabel } from '../../components/admin/github/githubIngestionFormat';

const repo = (over: Partial<GhRepository> = {}): GhRepository => ({
  id: 'r1',
  url: 'https://github.com/SAP-samples/abap-cheat-sheets',
  owner: 'SAP-samples',
  name: 'abap-cheat-sheets',
  full_name: 'SAP-samples/abap-cheat-sheets',
  enabled: true,
  branch_mode: 'linked',
  access_status: 'accessible',
  is_private: false,
  default_branch: 'main',
  license: 'Apache-2.0',
  description: null,
  source: 'manual',
  branches_known: 4,
  branch_commits: {},
  last_checked_at: null,
  last_ingested_at: null,
  created_at: null,
  ...over,
});

const job = (over: Partial<GhJobProgress> = {}): GhJobProgress => ({
  id: 'j1',
  status: 'running',
  mode: 'sync',
  created_at: null,
  started_at: '2026-12-16T10:00:00Z',
  finished_at: null,
  paused_at: null,
  limit_reached: false,
  repositories_total: 1,
  repositories_done: 1,
  linked_repositories: 1,
  branches_discovered: 3,
  folders_discovered: 12,
  files_discovered: 40,
  links_discovered: 120,
  links_processed: 60,
  nested_links_processed: 25,
  external_processed: 4,
  files_extracted: 30,
  files_unchanged: 0,
  duplicates: 2,
  documents_registered: 28,
  documents_removed: 0,
  failed: 3,
  skipped: 10,
  current_url: 'https://github.com/SAP-samples/abap-cheat-sheets/blob/main/README.md',
  current_repository: 'SAP-samples/abap-cheat-sheets',
  current_depth: 1,
  api_blocked_until: null,
  progress_percent: 50,
  links_total: 120,
  links_open: 60,
  links_by_status: { done: 50, queued: 60 },
  links_by_kind: { blob: 40 },
  repositories_processing: ['SAP-samples/abap-cheat-sheets'],
  knowledge_base: { documents_by_status: { completed: 20, pending: 8 }, chunks: 345 },
  records: { discovered_links: 130, relationships: 125, resources: 30, chunks: 345 },
  error: null,
  ...over,
});

const overview = (over: Partial<GhOverview> = {}): GhOverview => ({
  enabled: true,
  token_configured: false,
  repositories: [repo(), repo({ id: 'r2', full_name: 'SAP-samples/other', url: 'https://github.com/SAP-samples/other', source: 'linked', enabled: false })],
  settings: {
    max_depth: 6,
    max_urls_per_job: 2000,
    max_file_bytes: 5 * 1024 * 1024,
    max_branches_per_repo: 20,
    follow_linked_repositories: true,
    max_linked_repositories: 10,
    follow_external_links: true,
    approved_external_domains: 'help.sap.com,example.org',
    max_external_depth: 2,
    include_source_code: false,
    request_delay_ms: 250,
    effective_external_domains: ['help.sap.com'],
  },
  job: null,
  active: false,
  ...over,
});

describe('AdminGithubIngestionPage', () => {
  it('lists configured and linked repositories and offers START INGESTION when idle', () => {
    const html = renderToStaticMarkup(<AdminGithubIngestionPage initial={overview()} />);
    expect(html).toContain('GitHub Knowledge Ingestion');
    expect(html).toContain('Configured repositories (1)');
    expect(html).toContain('Linked repositories found while crawling (1)');
    expect(html).toContain('Accessible');
    expect(html).toContain('START INGESTION');
    expect(html).not.toContain('PAUSE');
    expect(html).toContain('Adding or uploading only saves the URLs.');
    expect(html).toContain('No GITHUB_TOKEN is configured');
    // A domain the deployment allowlist does not permit is called out.
    expect(html).toContain('not permitted by the server&#x27;s outbound allowlist: example.org');
  });

  it('shows live progress, the current URL and job controls while running', () => {
    const html = renderToStaticMarkup(<AdminGithubIngestionPage initial={overview({ job: job(), active: true })} />);
    expect(html).toContain('aria-valuenow="50"');
    expect(html).toContain('50.0%');
    expect(html).toContain('Current URL');
    expect(html).toContain('blob/main/README.md');
    expect(html).toContain('PAUSE');
    expect(html).toContain('STOP');
    expect(html).toContain('RETRY FAILED LINKS (3)');
    expect(html).not.toContain('START INGESTION');
    expect(html).toContain('Chunks generated');
    expect(html).toContain('345');
  });

  it('offers RESUME for a paused job and hides the current URL', () => {
    const html = renderToStaticMarkup(<AdminGithubIngestionPage initial={overview({ job: job({ status: 'paused' }), active: true })} />);
    expect(html).toContain('RESUME');
    expect(html).not.toContain('Current URL');
  });

  it('disables START INGESTION when no repository is enabled', () => {
    const html = renderToStaticMarkup(
      <AdminGithubIngestionPage initial={overview({ repositories: [repo({ enabled: false })] })} />,
    );
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*><svg[^>]*>.*?<\/svg> START INGESTION/);
  });
});

describe('github ingestion formatting', () => {
  it('parses URL lists from text, deduplicated, ignoring non-URLs', () => {
    expect(parseUrlList('https://github.com/a/b\nhttps://github.com/a/b, junk ; http://github.com/c/d')).toEqual([
      'https://github.com/a/b',
      'http://github.com/c/d',
    ]);
  });

  it('describes every required metric', () => {
    const labels = jobMetrics(job(), 1).map(([label]) => label);
    for (const label of [
      'Configured repositories',
      'Repositories processed',
      'Repositories in progress',
      'Branches discovered',
      'Folders discovered',
      'Files discovered',
      'Links discovered',
      'Nested links processed',
      'External pages processed',
      'Files extracted',
      'Failed files and links',
      'Chunks generated',
      'Database records',
    ]) {
      expect(labels).toContain(label);
    }
    expect(jobMetrics(job(), 1).find(([l]) => l === 'Database records')?.[1]).toBe('630');
  });

  it('labels skip reasons', () => {
    expect(skipLabel('domain_not_approved')).toBe('domain not approved');
    expect(skipLabel('some_new_reason')).toBe('some new reason');
    expect(skipLabel(null)).toBe('');
  });
});
