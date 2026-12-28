import React, { useMemo, useState } from 'react';
import { ChevronDown, ChevronLeft, ChevronRight, FileText, Minimize2, X } from 'lucide-react';
import {
  apiApproveDocumentDiscovery,
  apiCancelDocumentDiscovery,
  apiGetInternalRfpVerification,
  apiReviseDocumentDiscovery,
  apiSubmitDocumentDiscoveryAnswers,
  type DiscoveryQuestion,
  type DiscoverySession,
} from '../../services/api';
import { discoveryBatchIdentity, normalizeDiscoveryOptions } from './documentDiscovery';

interface Props {
  session: DiscoverySession;
  onChange: (session: DiscoverySession | null) => void;
  onGenerate: (session: DiscoverySession) => void;
  onRegenerateSection: (session: DiscoverySession, sectionId: string) => void;
  preview?: boolean;
  canAccessVerification?: boolean;
}

const answerText = (value: unknown): string => {
  if (Array.isArray(value)) return value.join(', ');
  if (value && typeof value === 'object') return Object.values(value as Record<string, unknown>).filter(Boolean).join(' – ');
  if (value === true) return 'Yes';
  if (value === false) return 'No';
  return String(value ?? '');
};

const selected = (value: unknown, option: string): boolean => Array.isArray(value) && value.includes(option);
const isOtherOption = (option: string): boolean => /^other\b/i.test(option.trim());
const quantityUnits: Record<string, string> = {
  daily_usage_events: 'events per day',
  peak_event_throughput: 'events per second',
  invoice_processing_volume: 'invoices per billing cycle',
  annual_customer_growth: 'percent per year',
};
const quantityScales = ['units', 'thousand', 'million', 'billion'];
const statusText = (status: unknown) => typeof status === 'string' ? status.replaceAll('_', ' ') : 'not executed';

const summaryDrafts = (requirements: Record<string, { value: unknown }>): Record<string, string> =>
  Object.fromEntries(Object.entries(requirements).map(([key, item]) => [key, answerText(item.value)]));

export const DocumentQuestionnaire: React.FC<Props> = ({ session, onChange, onGenerate, onRegenerateSection, preview = false, canAccessVerification = false }) => {
  const [answers, setAnswers] = useState<Record<string, unknown>>({});
  const [otherDrafts, setOtherDrafts] = useState<Record<string, string>>({});
  const [active, setActive] = useState(0);
  const [review, setReview] = useState(false);
  const [minimized, setMinimized] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [summaryDraft, setSummaryDraft] = useState<Record<string, string>>(() => summaryDrafts(session.requirements));
  const [quantityDrafts, setQuantityDrafts] = useState<Record<string, { amount: string; unit: string; scale: string }>>({});

  // Only a new question batch resets progress. A retry or same-batch session refresh
  // must not send the user back to the first question. (Adjusted during render, not in an effect.)
  const batchIdentity = discoveryBatchIdentity(session.id, session.active_question_batch_id, session.version);
  const [shownBatch, setShownBatch] = useState(batchIdentity);
  if (shownBatch !== batchIdentity) {
    setShownBatch(batchIdentity);
    setAnswers({});
    setOtherDrafts({});
    setQuantityDrafts({});
    setActive(0);
    setReview(false);
  }

  // A new session version brings new requirement values for the review step.
  const summaryVersion = `${session.id}:${session.version}`;
  const [shownSummary, setShownSummary] = useState(summaryVersion);
  if (shownSummary !== summaryVersion) {
    setShownSummary(summaryVersion);
    setSummaryDraft(summaryDrafts(session.requirements));
  }

  const question = session.questions[active];
  const progress = session.questions.length ? `Question ${active + 1} of ${session.questions.length}` : 'Requirements review';
  const canAdvance = useMemo(() => {
    if (!question || !question.required) return true;
    const value = answers[question.requirement_key];
    if (question.input_type === 'multi_select') return Array.isArray(value) && value.length > 0;
    return value !== undefined && value !== null && value !== '' && value !== 'Other';
  }, [answers, question]);

  const setAnswer = (key: string, value: unknown) => setAnswers((current) => ({ ...current, [key]: value }));

  const advance = () => {
    if (!canAdvance) return;
    if (active === session.questions.length - 1) setReview(true);
    else setActive((current) => current + 1);
  };

  const chooseSingle = (option: string) => {
    if (!question) return;
    setAnswer(question.requirement_key, option);
    if (option !== 'Other') {
      if (active === session.questions.length - 1) setReview(true);
      else setActive((current) => current + 1);
    }
  };

  const skipQuestion = () => {
    if (!question || question.required) return;
    setAnswer(question.requirement_key, 'Skip');
    setOtherDrafts((current) => ({ ...current, [question.requirement_key]: '' }));
    advanceFrom(active);
  };

  const advanceFrom = (index: number) => {
    if (index === session.questions.length - 1) setReview(true);
    else setActive(index + 1);
  };

  const submit = async () => {
    setBusy(true);
    setError('');
    const readyAnswers = { ...answers };
    for (const item of session.questions) {
      const key = item.requirement_key;
      if (readyAnswers[key] === 'Other') readyAnswers[key] = otherDrafts[key]?.trim() || '';
      if (item.input_type === 'date_range' && readyAnswers[key] && typeof readyAnswers[key] === 'object') {
        const range = readyAnswers[key] as { start?: string; end?: string };
        readyAnswers[key] = [range.start, range.end].filter(Boolean).join(' through ');
      }
    }
    try {
      const updated = preview
        ? { ...session, status: 'requirements_review', questions: [], answers: { ...session.answers, ...readyAnswers }, version: session.version + 1,
            requirements: { ...session.requirements, ...Object.fromEntries(Object.entries(readyAnswers).filter(([, value]) => value !== 'Skip').map(([key, value]) => [key, { value, source: 'preview_fixture', confirmation: 'user_confirmed', confidence: 1 }])) },
            unresolved_critical: session.unresolved_critical.filter((key) => !readyAnswers[key] || readyAnswers[key] === 'Skip'),
            answer_message_id: 'local-preview-answer', answer_message_content: `RFP Requirements:\n${session.questions.map((item) => `- ${item.title || item.category}: ${readyAnswers[item.requirement_key] === 'Skip' ? 'Skipped' : answerText(readyAnswers[item.requirement_key]) || 'No answer'}`).join('\n')}` }
        : await apiSubmitDocumentDiscoveryAnswers(session, readyAnswers);
      onChange(updated);
      setAnswers({});
      setOtherDrafts({});
      setActive(0);
      setReview(false);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not save answers');
    } finally {
      setBusy(false);
    }
  };

  const approve = async () => {
    setBusy(true);
    setError('');
    try { onChange(preview ? { ...session, status: 'awaiting_approval', approved_at: new Date().toISOString(), version: session.version + 1 } : await apiApproveDocumentDiscovery(session)); }
    catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not approve requirements'); }
    finally { setBusy(false); }
  };

  const revise = async () => {
    setBusy(true);
    setError('');
    try { onChange(await apiReviseDocumentDiscovery(session)); }
    catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not start a new requirements revision'); }
    finally { setBusy(false); }
  };

  const downloadVerification = async () => {
    setError('');
    try {
      const report = await apiGetInternalRfpVerification(session.id);
      const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }));
      const link = document.createElement('a');
      link.href = url;
      link.download = 'rfp-internal-verification.json';
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not download verification');
    }
  };

  const saveSummary = async () => {
    const edits = Object.fromEntries(Object.entries(summaryDraft).filter(([key, value]) =>
      value.trim() !== answerText(session.requirements[key]?.value).trim()));
    if (!Object.keys(edits).length) return;
    setBusy(true);
    setError('');
    try {
      onChange(preview
        ? { ...session, status: 'requirements_review', version: session.version + 1,
            requirements: { ...session.requirements, ...Object.fromEntries(Object.entries(edits).map(([key, value]) => [key, { value, source: 'preview_fixture', confirmation: 'user_confirmed', confidence: 1 }])) },
            answers: { ...session.answers, ...edits }, unresolved_critical: session.unresolved_critical.filter((key) => edits[key] === undefined || !edits[key].trim()) }
        : await apiSubmitDocumentDiscoveryAnswers(session, edits));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not save requirement edits');
    } finally { setBusy(false); }
  };

  const close = async () => {
    if (session.status === 'generating') return;
    if (session.status === 'completed') { onChange(null); return; }
    const hasDraft = Object.values(answers).some((value) => value !== undefined && value !== '');
    if (hasDraft && !window.confirm('Close discovery and discard answers that have not been submitted?')) return;
    setBusy(true);
    setError('');
    try { onChange(preview ? { ...session, status: 'cancelled', version: session.version + 1 } : await apiCancelDocumentDiscovery(session)); }
    catch (reason) { setError(reason instanceof Error ? reason.message : 'Could not close discovery'); }
    finally { setBusy(false); }
  };

  const renderAnswer = (item: DiscoveryQuestion) => {
    const key = item.requirement_key;
    const value = answers[key];
    const rowClass = 'flex min-h-10 w-full items-center gap-2.5 rounded-lg border border-divider px-3 py-2 text-left text-[13px] leading-5 text-ink transition-colors duration-150 hover:bg-surface-alt focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus motion-reduce:transition-none';
    const activeRow = 'border-primary bg-selected';

    if (item.input_type === 'single_select' || item.input_type === 'boolean') {
      const options = item.options?.length ? normalizeDiscoveryOptions(item.options) : ['Yes', 'No'];
      return <div className="mt-4 space-y-2" role="radiogroup" aria-label={item.text}>
        {options.map((option) => {
          const isOther = isOtherOption(option);
          const checked = value === option || (isOther && value === 'Other');
          return <div key={option}>
            <button type="button" role="radio" aria-checked={checked} onClick={() => chooseSingle(isOther ? 'Other' : option)} className={`${rowClass} ${checked ? activeRow : 'bg-transparent'}`}>
              <span aria-hidden="true" className={`grid h-4 w-4 shrink-0 place-items-center rounded-full border ${checked ? 'border-primary' : 'border-control'}`}>{checked && <span className="h-2 w-2 rounded-full bg-primary" />}</span>
              <span>{isOther ? 'Other (Specify)' : option}</span>
            </button>
            {isOther && checked && <input autoFocus value={otherDrafts[key] ?? ''} onChange={(event) => setOtherDrafts((current) => ({ ...current, [key]: event.target.value }))} onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); advance(); } }} placeholder="Type your answer" aria-label={`Specify ${item.title || item.category}`} className="mt-2 min-h-10 w-full rounded-lg border border-divider bg-panel px-3 text-sm text-ink outline-none focus:border-focus focus:ring-2 focus:ring-focus/20" />}
          </div>;
        })}
      </div>;
    }

    if (item.input_type === 'multi_select') {
      return <div className="mt-4 space-y-2">
        {normalizeDiscoveryOptions(item.options ?? []).map((option) => {
          const checked = selected(value, option);
          const isOther = isOtherOption(option);
          return <div key={option}>
            <label className={`${rowClass} cursor-pointer ${checked ? activeRow : 'bg-transparent'}`}>
              <input type="checkbox" checked={checked} onChange={() => {
                const previous = Array.isArray(value) ? value as string[] : [];
                setAnswer(key, checked ? previous.filter((entry) => entry !== option) : [...previous, option]);
              }} className="h-4 w-4 shrink-0 accent-primary" />
              <span>{isOther ? 'Other (Specify)' : option}</span>
            </label>
            {isOther && checked && <input value={otherDrafts[key] ?? ''} onChange={(event) => setOtherDrafts((current) => ({ ...current, [key]: event.target.value }))} placeholder="Type your answer" aria-label={`Specify ${item.title || item.category}`} className="mt-2 min-h-10 w-full rounded-lg border border-divider bg-panel px-3 text-sm text-ink outline-none focus:border-focus focus:ring-2 focus:ring-focus/20" />}
          </div>;
        })}
      </div>;
    }

    if (item.input_type === 'date_range') {
      const range = value && typeof value === 'object' ? value as { start?: string; end?: string } : {};
      return <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2"><label className="text-xs text-secondary">Start date<input type="date" value={range.start ?? ''} onChange={(event) => setAnswer(key, { ...range, start: event.target.value })} className="mt-1 min-h-10 w-full rounded-lg border border-divider bg-panel px-3 text-sm text-ink" /></label><label className="text-xs text-secondary">End date<input type="date" value={range.end ?? ''} onChange={(event) => setAnswer(key, { ...range, end: event.target.value })} className="mt-1 min-h-10 w-full rounded-lg border border-divider bg-panel px-3 text-sm text-ink" /></label></div>;
    }

    const unit = quantityUnits[key];
    if (unit && ['number', 'short_text'].includes(item.input_type)) {
      const quantity = quantityDrafts[key] ?? { amount: '', unit: '', scale: 'units' };
      const updateQuantity = (update: Partial<typeof quantity>) => {
        const next = { ...quantity, ...update };
        setQuantityDrafts((current) => ({ ...current, [key]: next }));
        setAnswer(key, next.amount && [next.amount, next.scale === 'units' ? '' : next.scale, next.unit].filter(Boolean).join(' '));
      };
      return <div className="mt-4 flex flex-wrap gap-2">
        <input type="number" min={0} step="any" aria-label={item.title} value={quantity.amount} onChange={(event) => updateQuantity({ amount: event.target.value })} className="min-h-10 min-w-24 flex-1 rounded-lg border border-divider bg-panel px-3" />
        <select aria-label="Scale" value={quantity.scale} onChange={(event) => updateQuantity({ scale: event.target.value })} className="min-h-10 rounded-lg border border-divider bg-panel px-2">
          {(key === 'annual_customer_growth' ? ['units'] : quantityScales).map((scale) => <option key={scale}>{scale}</option>)}
        </select>
        <select aria-label="Unit" value={quantity.unit} onChange={(event) => updateQuantity({ unit: event.target.value })} className="min-h-10 rounded-lg border border-divider bg-panel px-2">
          <option value="">Unit to confirm</option>
          <option>{unit}</option>
        </select>
      </div>;
    }
    const inputType = item.input_type === 'date' || item.input_type === 'number' ? item.input_type : 'text';
    const label = item.title || item.category || 'Your answer';
    if (item.input_type === 'long_text') return <textarea value={String(value ?? '')} onChange={(event) => setAnswer(key, event.target.value)} onKeyDown={(event) => { if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); advance(); } }} rows={3} aria-label={label} placeholder={item.description || 'Type your answer…'} className="mt-4 min-h-20 w-full resize-y rounded-lg border border-divider bg-panel px-3 py-2.5 text-sm leading-5 text-ink outline-none placeholder:text-secondary focus:border-focus focus:ring-2 focus:ring-focus/20" />;
    return <input type={inputType} value={String(value ?? '')} onChange={(event) => setAnswer(key, inputType === 'number' && event.target.value ? Number(event.target.value) : event.target.value)} onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); advance(); } }} aria-label={label} placeholder={item.description || 'Type your answer…'} className="mt-4 min-h-10 w-full rounded-lg border border-divider bg-panel px-3 text-sm text-ink outline-none placeholder:text-secondary focus:border-focus focus:ring-2 focus:ring-focus/20" />;
  };

  if (minimized) return <div className="mx-auto mb-3 flex w-[calc(100%-1.5rem)] max-w-[840px] items-center gap-3 rounded-xl border border-divider bg-panel px-3 py-2 text-ink shadow-sm" aria-label="Minimized RFP requirements discovery">
    <FileText size={17} strokeWidth={1.7} aria-hidden="true" />
    <span className="min-w-0 flex-1 truncate text-xs font-semibold">RFP Requirements Discovery <span className="font-normal text-secondary">· {progress}</span></span>
    <button type="button" onClick={() => setMinimized(false)} aria-label="Restore questionnaire" title="Restore questionnaire" className="rounded-md p-1.5 hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"><ChevronDown size={16} className="rotate-180" /></button>
     <button type="button" onClick={close} disabled={busy || session.status === 'generating'} aria-label="Close questionnaire" title="Close questionnaire" className="rounded-md p-1.5 hover:bg-hover disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"><X size={16} /></button>
  </div>;

  return <div className="pointer-events-none mx-auto mb-3 flex w-full justify-center px-3" data-testid="discovery-popup-wrap">
    <section className="pointer-events-auto flex max-h-[min(68vh,560px)] w-full max-w-[840px] flex-col overflow-hidden rounded-[18px] border border-divider bg-panel text-ink shadow-[var(--shadow-floating)]" aria-label="RFP Requirements Discovery">
      <header className="flex shrink-0 items-center gap-3 border-b border-divider bg-surface-strong px-4 py-3 text-ink sm:px-5">
        <FileText size={18} strokeWidth={1.7} aria-hidden="true" className="shrink-0" />
        <div className="min-w-0 flex-1">
          <h2 className="m-0 text-sm font-semibold leading-5">RFP Requirements Discovery</h2>
          <p className="m-0 truncate text-xs text-secondary">A few details will help shape your proposal.</p>
        </div>
        <span className="hidden whitespace-nowrap text-xs text-secondary sm:inline" aria-live="polite">{progress}</span>
        <button type="button" onClick={() => setMinimized(true)} aria-label="Minimize questionnaire" title="Minimize" className="rounded-md p-1.5 text-ink hover:bg-accent-soft focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"><Minimize2 size={16} strokeWidth={1.7} /></button>
        <button type="button" onClick={close} disabled={busy || session.status === 'generating'} aria-label="Close questionnaire" title="Close" className="rounded-md p-1.5 text-ink hover:bg-accent-soft disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"><X size={17} strokeWidth={1.7} /></button>
      </header>

      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4 sm:px-5 sm:py-5" aria-live="polite">
        {session.status === 'awaiting_approval' ? <div>
          <h3 className="m-0 text-base font-semibold">Requirements approved</h3>
          <p className="mb-0 mt-1 text-sm text-secondary">Your approved details are ready. Generate the RFP in this chat.</p>
          {preview ? <p className="mb-0 mt-3 text-xs text-secondary">Development preview only · generation is disabled.</p> : <button type="button" disabled={busy} onClick={() => onGenerate(session)} className="mt-4 min-h-10 rounded-lg bg-primary px-4 text-sm font-semibold text-on-action hover:bg-primary-hover disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus focus-visible:ring-offset-2">Generate RFP with Scholar</button>}
        </div> : session.status === 'generating' ? <div>
          <h3 className="m-0 text-base font-semibold">Generating your RFP</h3>
          <p role="status" aria-live="polite" className="mb-0 mt-2 text-sm text-secondary">{session.generation_progress?.message || 'Preparing the section plan and retrieving SAP evidence…'}</p>
          {session.generation_progress?.total ? <p className="mb-0 mt-2 text-xs text-secondary">{session.generation_progress.completed ?? 0} of {session.generation_progress.total} sections complete</p> : null}
        </div> : session.status === 'generation_failed' ? <div>
          <h3 className="m-0 text-base font-semibold">Generation paused</h3>
          <p className="mb-0 mt-2 text-sm text-secondary">{session.generation_progress?.message || 'The approved requirements are saved. Retry generation when ready.'}</p>
          <button type="button" onClick={() => onGenerate(session)} disabled={busy} className="mt-4 min-h-10 rounded-lg bg-primary px-4 text-sm font-semibold text-on-action hover:bg-primary-hover disabled:opacity-50">Retry generation</button>
        </div> : session.status === 'completed' ? <div>
          <h3 className="m-0 text-base font-semibold">RFP draft ready for review</h3>
          <p className="mb-0 mt-1 text-sm text-secondary">{session.generation_progress?.message || 'Open the draft in the chat response.'}</p>
          {['failed', 'partial'].includes(session.quality_report?.export?.status) && <button type="button" onClick={() => onGenerate(session)} disabled={busy || preview}
            className="mt-3 rounded-md border border-control px-3 py-1.5 text-sm font-semibold hover:bg-surface-alt disabled:opacity-50">Retry exports</button>}
          <ul className="mt-3 max-h-48 space-y-2 overflow-auto rounded-lg border border-divider bg-panel/70 p-3 text-sm">
            {session.generation_sections.map((section) => <li key={section.id} className="flex items-center gap-2">
              <span className="min-w-0 flex-1">{section.title}</span>
              <button type="button" disabled={busy || preview} onClick={() => onRegenerateSection(session, section.id)} className="shrink-0 rounded-md border border-control px-2.5 py-1 text-xs font-medium hover:bg-surface-alt disabled:opacity-50">Regenerate</button>
            </li>)}
          </ul>
          <button type="button" onClick={revise} disabled={busy || preview}
            className="mt-3 rounded-md border border-control px-3 py-1.5 text-sm font-semibold hover:bg-surface-alt disabled:opacity-50">Revise requirements</button>
          {canAccessVerification && !preview && <button type="button" onClick={downloadVerification}
            className="ml-2 mt-3 rounded-md border border-control px-3 py-1.5 text-sm font-semibold hover:bg-surface-alt">Download internal verification</button>}
          {error && <p role="alert" className="mt-3 text-sm text-error">{error}</p>}
          <details className="mt-3 text-xs text-secondary">
            <summary className="cursor-pointer font-semibold">Review checks and requirement traceability</summary>
            <dl className="grid grid-cols-2 gap-1">
              {Object.entries(session.quality_report ?? {}).filter(([, check]) => typeof check === 'object' && check?.status).map(([key, check]) => <React.Fragment key={key}><dt>{key.replaceAll('_', ' ')}</dt><dd>{statusText(check.status)}</dd></React.Fragment>)}
            </dl>
            <ul className="max-h-40 list-disc overflow-auto pl-4">
              {session.traceability_matrix.map((row) => <li key={row.requirement_id} title={row.remaining_gap}>{row.requirement_id} · {row.document_section} · {statusText(row.coverage_status)}</li>)}
            </ul>
          </details>
        </div> : session.questions.length === 0 ? <div>
          <h3 className="m-0 text-base font-semibold">Review your requirements</h3>
          <p className="mb-0 mt-1 text-xs text-secondary">Edit any detail before approval. These values will be checked again.</p>
          <ul className="mt-3 max-h-56 space-y-2 overflow-auto rounded-lg border border-divider bg-panel/70 p-3 text-sm">
            {Object.entries(session.requirements).map(([key, item]) => <li key={key} className="grid gap-1 sm:grid-cols-[minmax(150px,0.8fr)_minmax(180px,1.2fr)] sm:items-center">
              <label htmlFor={`req-${key}`} className="font-semibold">{key.replaceAll('_', ' ')} <span className="block text-xs font-normal text-secondary">{item.source === 'attachment' ? 'Document detected' : item.clarification_status === 'required' ? 'Clarification required' : statusText(item.confirmation)}</span>{item.clarification_status === 'required' && <span className="block text-xs font-normal text-warning">Clarification required</span>}{item.validation_issue && <span className="block text-xs font-normal text-warning">{item.validation_issue}</span>}{item.evidence && item.source === 'attachment' && <span className="block text-xs font-normal italic text-secondary">Evidence: {item.evidence}</span>}</label>
              <input id={`req-${key}`} value={summaryDraft[key] ?? ''} onChange={(event) => setSummaryDraft((current) => ({ ...current, [key]: event.target.value }))} className="min-h-9 w-full rounded-md border border-divider bg-panel px-2.5 text-sm text-ink outline-none focus:border-focus focus:ring-2 focus:ring-focus/20" />
            </li>)}
          </ul>
          {session.assumptions.length > 0 && <p className="mb-0 mt-2 text-xs text-secondary">Unconfirmed assumptions for review: {session.assumptions.join(' · ')}</p>}
          {session.ambiguities.map((item, index) => <p key={`ambiguity-${index}`} className="mb-0 mt-2 text-xs text-warning">Needs clarification: {item.explanation}</p>)}
          {session.conflicts.map((item, index) => <p key={`conflict-${index}`} className="mb-0 mt-2 text-xs text-warning">Conflicting details: {item.description}</p>)}
          {session.unresolved_critical.length > 0 && <p className="mb-0 mt-3 text-xs text-warning">Still needed: {session.unresolved_critical.join(', ')}</p>}
          {error && <p role="alert" className="mb-0 mt-3 text-sm text-error">{error}</p>}
          <div className="mt-4 flex flex-wrap gap-2">
            <button type="button" onClick={saveSummary} disabled={busy || !Object.entries(summaryDraft).some(([key, value]) => value.trim() !== answerText(session.requirements[key]?.value).trim())} className="min-h-10 rounded-lg border border-control px-4 text-sm font-semibold text-ink hover:bg-surface-alt disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus">{busy ? 'Saving…' : 'Save edits and recheck'}</button>
            <button type="button" onClick={approve} disabled={busy || session.unresolved_critical.length > 0 || session.conflicts.length > 0 || session.ambiguities.some((item) => session.unresolved_critical.includes(item.requirement_key))} className="min-h-10 rounded-lg bg-primary px-4 text-sm font-semibold text-on-action hover:bg-primary-hover disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus focus-visible:ring-offset-2">{busy ? 'Approving…' : 'Approve requirements'}</button>
          </div>
        </div> : review ? <div>
          <h3 className="m-0 text-base font-semibold">Review your answers</h3>
          <p className="mb-0 mt-1 text-xs text-secondary">You can go back to adjust any answer before submitting.</p>
          <ul className="mt-3 space-y-2 text-sm">{session.questions.map((item) => {
            const value = answers[item.requirement_key];
            const includesOther = Array.isArray(value) && value.includes('Other');
            const display = value === 'Other' ? (otherDrafts[item.requirement_key] || 'Other (not specified)')
              : includesOther ? [...(value as string[]).filter((option) => option !== 'Other'), otherDrafts[item.requirement_key] || 'Other (not specified)'].join(', ')
                : value === 'Skip' ? 'Skipped' : answerText(value) || 'No answer';
            return <li key={item.id} className="rounded-lg border border-divider bg-panel/70 px-3 py-2"><span className="font-semibold">{item.title || item.category}:</span> {display}</li>;
          })}</ul>
          {error && <p role="alert" className="mb-0 mt-3 text-sm text-error">{error}</p>}
          <footer className="mt-4 flex items-center justify-between gap-3 border-t border-divider pt-3">
            <button type="button" onClick={() => { setReview(false); setActive(Math.max(0, session.questions.length - 1)); }} className="inline-flex min-h-9 items-center gap-1 rounded-lg border border-control px-3 text-sm hover:bg-surface-alt focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"><ChevronLeft size={15} /> Back</button>
            <button type="button" onClick={submit} disabled={busy || !Object.keys(answers).length} className="min-h-9 rounded-lg bg-primary px-4 text-sm font-semibold text-on-action hover:bg-primary-hover disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus focus-visible:ring-offset-2">{busy ? 'Submitting…' : 'Submit Answers'}</button>
          </footer>
        </div> : question ? <div key={question.id} className="animate-in fade-in duration-150 motion-reduce:animate-none">
          <div className="mb-3 flex items-center justify-between gap-3 sm:hidden"><span className="text-xs font-medium text-secondary">{progress}</span><span className="text-xs text-secondary">{question.required ? 'Required' : 'Optional'}</span></div>
          <h3 className="m-0 text-[15px] font-semibold leading-6">{question.text}</h3>
          {question.description && <p className="mb-0 mt-1 text-sm leading-5 text-secondary">{question.description}</p>}
          {renderAnswer(question)}
          {error && <p role="alert" className="mb-0 mt-3 text-sm text-error">{error}</p>}
          <footer className="mt-4 flex items-center justify-between gap-2 border-t border-divider pt-3">
            <button type="button" onClick={() => active > 0 ? setActive(active - 1) : setMinimized(true)} className="inline-flex min-h-9 items-center gap-1 rounded-lg border border-control bg-transparent px-3 text-sm text-ink hover:bg-surface-alt focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus">{active > 0 ? <><ChevronLeft size={15} /> Previous</> : <><Minimize2 size={14} /> Later</>}</button>
            <div className="flex items-center gap-2">
              {!question.required && <button type="button" onClick={skipQuestion} className="min-h-9 rounded-lg px-3 text-sm text-secondary hover:bg-surface-alt focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus">Skip</button>}
              {active < session.questions.length - 1 ? <button type="button" onClick={advance} disabled={!canAdvance} className="inline-flex min-h-9 items-center gap-1 rounded-lg bg-primary px-4 text-sm font-semibold text-on-action hover:bg-primary-hover disabled:cursor-not-allowed disabled:opacity-45 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus focus-visible:ring-offset-2">Next <ChevronRight size={15} /></button>
                : <button type="button" onClick={() => setReview(true)} disabled={!canAdvance} className="min-h-9 rounded-lg bg-primary px-4 text-sm font-semibold text-on-action hover:bg-primary-hover disabled:cursor-not-allowed disabled:opacity-45 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus focus-visible:ring-offset-2">Review Answers</button>}
            </div>
          </footer>
        </div> : null}
      </div>
    </section>
  </div>;
};
