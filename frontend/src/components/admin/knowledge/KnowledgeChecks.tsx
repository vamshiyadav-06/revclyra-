import type { KnowledgeCheck, KnowledgeCheckLimits, KnowledgeUpdateDetail } from '../../../services/api';
import { BADGE, CHECK_LABELS, KB_STATE_LABELS, STATE_LABELS, checkFindings, checkResult, checksWithSkipped } from './knowledgeText';

const SYMBOL = { true: '✔', false: '✖', null: '–' } as const;

/** Every quality check with its result; a failed one also shows what was measured and what is required. */
export function KnowledgeChecks({ checks, limits }: { checks: KnowledgeCheck[]; limits?: KnowledgeCheckLimits | null }) {
  const failed = checks.some((check) => check.passed === false);
  return (
    <>
      <ul className="ki-checks">
        {checksWithSkipped(checks).map((check) => {
          const findings = checkFindings(check, limits);
          return (
            <li key={check.name}>
              <span className={BADGE[check.passed === true ? 'success' : check.passed === false ? 'danger' : 'neutral']}>
                <span aria-hidden="true">{SYMBOL[`${check.passed}`]}</span> {checkResult(check.passed)}</span>{' '}
              {CHECK_LABELS[check.name] ?? check.name}{check.mandatory ? '' : ' (informational)'}
              {findings.length > 0 && <ul className="ki-findings">{findings.map((line, i) => <li key={i}>{line}</li>)}</ul>}
            </li>
          );
        })}
      </ul>
      {failed && limits && <p className="ki-muted">Required values are the current server settings; those used at the time were not recorded.</p>}
    </>
  );
}

const https = (url: string | null) => (url?.startsWith('https://') ? url : null);

/** What the update duplicates. The server compares content exactly, so there is no similarity score to show. */
export function KnowledgeDuplicate({ duplicate }: { duplicate: NonNullable<KnowledgeUpdateDetail['duplicate']> }) {
  const { updates, documents } = duplicate;
  const link = (url: string | null) => https(url) && (
    <a href={https(url)!} target="_blank" rel="noopener noreferrer" className="ki-break">{url}</a>
  );
  return (
    <section className="org-notice ki-ready" aria-label="Duplicate detection">
      <strong>Duplicate detected</strong>
      <dl className="ki-facts">
        {updates.map((match) => (
          <div key={match.ref} className="ki-fact-row">
            <dt>Duplicate of</dt>
            <dd>{match.ref}: {match.title} ({STATE_LABELS[match.state] ?? match.state}){https(match.url) && <div>{link(match.url)}</div>}</dd>
          </div>
        ))}
        {documents.map((match) => (
          <div key={match.filename} className="ki-fact-row">
            <dt>Same file as</dt>
            <dd className="ki-break">{match.title} ({KB_STATE_LABELS[match.kb_state] ?? match.kb_state}{match.update_ref ? `, from ${match.update_ref}` : ''})
              {https(match.url) && <div>{link(match.url)}</div>}</dd>
          </div>
        ))}
        {updates.length > 0 && <><dt>Matching text hash</dt><dd className="ki-break ki-hash">{duplicate.content_fingerprint}</dd></>}
        {documents.length > 0 && <><dt>Matching file hash</dt><dd className="ki-break ki-hash">{duplicate.file_sha256}</dd></>}
      </dl>
      {updates.length + documents.length === 0
        ? <p>The record it matched no longer exists.</p>
        : <p>The content is identical. Duplicates are found by exact comparison, so no confidence score is recorded.</p>}
    </section>
  );
}
