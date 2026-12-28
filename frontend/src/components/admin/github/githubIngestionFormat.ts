import type { GhJobProgress, GhRepository } from '../../../services/api';

export const JOB_ACTIVE = new Set(['queued', 'running', 'paused']);

export const ACCESS_LABEL: Record<GhRepository['access_status'], string> = {
  unchecked: 'Not checked',
  accessible: 'Accessible',
  not_found: 'Not found',
  no_access: 'No access',
  rate_limited: 'Rate limited',
  error: 'Error',
};

export const ACCESS_BADGE: Record<GhRepository['access_status'], string> = {
  unchecked: 'org-badge',
  accessible: 'org-badge org-badge-active',
  not_found: 'org-badge org-badge-danger',
  no_access: 'org-badge org-badge-danger',
  rate_limited: 'org-badge org-badge-warn',
  error: 'org-badge org-badge-danger',
};

export const JOB_BADGE: Record<string, string> = {
  running: 'org-badge org-badge-active',
  queued: 'org-badge org-badge-brand',
  paused: 'org-badge org-badge-warn',
  stopped: 'org-badge',
  completed: 'org-badge org-badge-active',
  failed: 'org-badge org-badge-danger',
};

export const SKIP_REASONS: Record<string, string> = {
  domain_not_approved: 'domain not approved',
  max_depth: 'beyond maximum depth',
  max_external_depth: 'beyond external depth',
  url_limit: 'URL limit reached',
  linked_repository_limit: 'linked-repository limit',
  linked_repositories_off: 'linked repositories off',
  external_links_off: 'external links off',
  robots_txt: 'disallowed by robots.txt',
  branch_mode_default_only: 'repository crawls its default branch only',
  branch_limit: 'branch limit reached',
  github_issues: 'GitHub issues page',
  github_pulls: 'GitHub pull requests page',
  github_other: 'other GitHub page',
  no_readable_text: 'no readable text (JavaScript-rendered page?)',
};

export const skipLabel = (reason: string | null) => (reason ? SKIP_REASONS[reason] ?? reason.replace(/_/g, ' ') : '');

export const parseUrlList = (text: string): string[] =>
  Array.from(new Set(text.split(/[\s,;]+/).map((s) => s.trim()).filter((s) => /^https?:\/\//i.test(s))));

export const formatBytes = (bytes: number) =>
  bytes >= 1024 * 1024 ? `${(bytes / (1024 * 1024)).toFixed(1)} MB` : `${Math.round(bytes / 1024)} KB`;

export const formatWhen = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : '—');

/** The dashboard's metric tiles, in display order: [label, value, hint?]. */
export function jobMetrics(job: GhJobProgress, configured: number): [string, string, string?][] {
  const kbDocs = Object.values(job.knowledge_base.documents_by_status).reduce((a, b) => a + b, 0);
  const records = job.records.discovered_links + job.records.relationships + job.records.resources + job.records.chunks;
  const n = (value: number) => value.toLocaleString('en-US');
  return [
    ['Configured repositories', n(configured)],
    ['Repositories processed', `${n(job.repositories_done)} / ${n(job.repositories_total + job.linked_repositories)}`,
      job.linked_repositories ? `${job.linked_repositories} linked` : undefined],
    ['Repositories in progress', n(job.repositories_processing.length)],
    ['Branches discovered', n(job.branches_discovered)],
    ['Folders discovered', n(job.folders_discovered)],
    ['Files discovered', n(job.files_discovered)],
    ['Links discovered', n(job.links_discovered)],
    ['Nested links processed', n(job.nested_links_processed)],
    ['External pages processed', n(job.external_processed)],
    ['Files extracted', n(job.files_extracted), job.files_unchanged ? `${n(job.files_unchanged)} unchanged, skipped` : undefined],
    ['Failed files and links', n(job.failed)],
    ['Chunks generated', n(job.knowledge_base.chunks), `${n(kbDocs)} knowledge-base documents`],
    ['Database records', n(records), 'links, relationships, resources and chunks'],
  ];
}
