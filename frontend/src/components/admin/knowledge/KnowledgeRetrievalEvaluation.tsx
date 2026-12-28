import type { KnowledgeEvalPart, KnowledgeEvalPassage, KnowledgeEvalQuestion, KnowledgeRetrievalEvaluation } from '../../../services/api';
import { BADGE, EVAL_PROFILE_LABELS, EVAL_QUESTION_KINDS, EVAL_VERDICTS, deltaTone, formatWhen, score, signedDelta } from './knowledgeText';

const percent = (value: number | undefined | null) => (typeof value === 'number' ? `${Math.round(value * 100)}%` : '–');
const utc = (iso?: string) => (iso ? `${iso}Z` : null); // recorded in UTC, without a zone

function MetricTable({ part, caption, labels, allowedDrop }: {
  part: KnowledgeEvalPart; caption: string; labels: Record<string, string>; allowedDrop: (name: string) => number | undefined;
}) {
  return (
    <div className="org-table-wrap">
      <table className="org-table ki-eval-table">
        <caption className="ki-caption">{caption}</caption>
        <thead><tr><th scope="col">Metric</th><th scope="col">Before (published)</th><th scope="col">After (with this document)</th>
          <th scope="col">Change</th><th scope="col">Allowed drop</th></tr></thead>
        <tbody>
          {Object.entries(part.metrics).map(([name, values]) => (
            <tr key={name}>
              <th scope="row">{labels[name] ?? name}</th>
              <td>{score(values.before)}</td><td>{score(values.after)}</td>
              <td><span className={BADGE[deltaTone(values.delta, allowedDrop(name))]}>{signedDelta(values.delta)}</span></td>
              <td>{score(allowedDrop(name))}</td>
            </tr>
          ))}
          <tr className="ki-eval-total">
            <th scope="row">Composite</th><td>{score(part.composite.before)}</td><td>{score(part.composite.after)}</td>
            <td><span className={BADGE[deltaTone(part.composite.delta)]}>{signedDelta(part.composite.delta)}</span></td><td />
          </tr>
        </tbody>
      </table>
    </div>
  );
}

function Passages({ label, passages }: { label: string; passages: KnowledgeEvalPassage[] }) {
  return (
    <div>
      <strong className="ki-muted">{label}</strong>
      {passages.length === 0 ? <p className="ki-muted">No passage was returned.</p> : (
        <ol className="ki-eval-passages">
          {passages.map((p) => (
            <li key={p.chunk_id} value={p.rank}>
              {p.is_new && <span className={BADGE.brand}>New document</span>}{' '}
              <span className="ki-break">{p.title || 'Untitled document'}</span>{' '}
              <span className="ki-muted">relevance {score(p.grade)}</span>
              {p.snippet && <div className="ki-muted ki-break">{p.snippet}</div>}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

function QuestionRow({ question, result, labels }: {
  question: KnowledgeEvalQuestion; labels: Record<string, string>;
  result?: NonNullable<KnowledgeRetrievalEvaluation['results']>[number];
}) {
  return (
    <details className="ki-eval-question">
      <summary>
        <span className={BADGE.neutral}>{EVAL_QUESTION_KINDS[question.kind] ?? question.kind}</span>{' '}
        <span className="ki-break">{question.text}</span>
        {result && (
          <span className="ki-muted"> · {score(result.baseline.composite)} → {score(result.candidate.composite)}{' '}
            <span className={BADGE[result.degraded ? 'danger' : deltaTone(result.delta)]}>{signedDelta(result.delta)}</span>
            {question.origin === 'document' && (result.new_content_rank != null
              ? ` · new document at rank ${result.new_content_rank}` : ' · new document not in the results')}
          </span>
        )}
      </summary>
      <dl className="ki-facts">
        <dt>Expected terms</dt><dd className="ki-break">{question.expected_terms.join(', ') || '–'}</dd>
        {question.reference && <><dt>Reference</dt><dd className="ki-break">{question.reference}</dd></>}
      </dl>
      {result && (
        <>
          <ul className="ki-eval-metrics">
            {Object.keys(result.candidate.metrics).map((name) => (
              <li key={name}>{labels[name] ?? name}: {score(result.baseline.metrics[name])} → {score(result.candidate.metrics[name])}</li>
            ))}
          </ul>
          <div className="ki-eval-runs">
            <Passages label="Before: published knowledge base" passages={result.baseline.top} />
            <Passages label="After: with this document (not published)" passages={result.candidate.top} />
          </div>
        </>
      )}
    </details>
  );
}

/** What the document-specific evaluation extracted, asked and measured, and why it passed or failed. */
export function KnowledgeRetrievalEvaluationView({ report }: { report: KnowledgeRetrievalEvaluation }) {
  const labels = Object.fromEntries((report.metric_definitions ?? []).map((m) => [m.name, m.label]));
  const config = report.config ?? {};
  const overrides = config.metric_drop_overrides ?? {};
  const allowedDrop = (name: string) => overrides[name] ?? config.max_metric_drop;
  const results = new Map((report.results ?? []).map((r) => [r.question_id, r]));
  const summary = report.summary;
  const verdict = summary ? EVAL_VERDICTS[summary.verdict] ?? { label: summary.verdict, tone: 'neutral' as const } : null;
  const profile = EVAL_PROFILE_LABELS.filter(([key]) => (report.profile[key] ?? []).length > 0);
  const questions = [...report.questions, ...(report.control_questions ?? [])];

  return (
    <section className="ki-eval" aria-label="Retrieval evaluation">
      <h4>Retrieval evaluation</h4>
      {report.status !== 'evaluated' || !summary ? (
        <p className="ki-muted">{report.questions.length} questions were generated from this document after chunking
          {report.prepared_at ? ` (${formatWhen(utc(report.prepared_at))})` : ''}. They are asked when validation runs.</p>
      ) : (
        <>
          <p>
            <span className={BADGE[report.passed ? 'success' : 'danger']}>{report.passed ? 'Passed' : 'Failed'}</span>{' '}
            {verdict && <span className={BADGE[verdict.tone]}>{verdict.label}</span>}{' '}
            <span className="ki-muted">
              {summary.document.questions} document questions{summary.control ? `, ${summary.control.questions} control questions` : ''}.
              {' '}New document in the top {String(config.top_k ?? '')} for {percent(summary.new_content_hit_rate)} of its questions
              {typeof config.min_new_content_hit_rate === 'number' ? ` (required: ${percent(config.min_new_content_hit_rate)})` : ''}.
              {' '}{summary.degraded_questions} questions got worse
              {typeof config.max_degraded_share === 'number' ? ` (allowed: ${percent(config.max_degraded_share)} of questions)` : ''}.
              {report.evaluated_at ? ` Evaluated ${formatWhen(utc(report.evaluated_at))}.` : ''}
            </span>
          </p>
          {(report.failures ?? []).length > 0 && (
            <div className="org-alert" role="note">
              <strong>Why validation failed</strong>
              <ul className="ki-list">{report.failures!.map((f, i) => <li key={i}>{f.message}</li>)}</ul>
            </div>
          )}
          <MetricTable part={summary.document} caption="Document questions" labels={labels} allowedDrop={allowedDrop} />
          {summary.control && <MetricTable part={summary.control} caption="Control questions" labels={labels} allowedDrop={allowedDrop} />}
          {typeof config.min_composite_gain === 'number' && (
            <p className="ki-muted">Required change of the composite score: {signedDelta(config.min_composite_gain)} or better
              {config.min_composite_gain <= 0 ? ' (maintaining quality is enough)' : ''}. Thresholds are those in force when it ran.</p>
          )}
        </>
      )}

      {profile.length > 0 && (
        <>
          <h4>Extracted from the document</h4>
          <dl className="ki-facts">
            {profile.map(([key, label]) => (
              <div key={key} className="ki-fact-row"><dt>{label}</dt><dd className="ki-break">{report.profile[key]!.join(', ')}</dd></div>
            ))}
          </dl>
        </>
      )}

      {questions.length > 0 && (
        <>
          <h4>Evaluation questions</h4>
          <div className="ki-eval-questions">
            {questions.map((q) => <QuestionRow key={q.id} question={q} result={results.get(q.id)} labels={labels} />)}
          </div>
        </>
      )}
    </section>
  );
}
