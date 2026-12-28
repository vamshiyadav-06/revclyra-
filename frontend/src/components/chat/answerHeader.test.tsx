import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import type { Message } from '../../types';
import animatedSignature from '../../assets/signature-rc-loader.svg?raw';
import staticSignature from '../../assets/signature-rc.svg?raw';

const auth = vi.hoisted(() => ({ user: null as { is_admin: boolean } | null }));
vi.mock('../../context/AuthContext', () => ({ useAuth: () => auth }));

const { ChatMessage } = await import('./ChatMessage');
const { GroundingScoreBadge } = await import('./GroundingScoreBadge');
const { thinkingTopic } = await import('./thinkingTopic');

const answer = (overrides: Partial<Message> = {}): Message => ({
  id: '7f1c2a9e-0000-4000-8000-000000000002',
  chat_id: 'c1',
  role: 'assistant',
  content: 'Convergent Invoicing groups billable items into billing documents.',
  created_at: '2026-11-03T10:00:00Z',
  citations: [],
  web_sources: [],
  regeneration_count: 1,
  token_usage: { used: 400, baseline: 1600, saved: 1200, cost: 400 },
  ...overrides,
});

const render = (message: Message, isStreaming = false, streamingStage?: string, thinkingPrompt?: string, showFinalThinkingTopic?: boolean) =>
  renderToStaticMarkup(
    <MemoryRouter>
      <ChatMessage
        message={message}
        isStreaming={isStreaming}
        streamingStage={streamingStage}
        thinkingPrompt={thinkingPrompt}
        showFinalThinkingTopic={showFinalThinkingTopic}
        onRegenerate={() => {}}
      />
    </MemoryRouter>,
  );

/** The classes of the nearest `tag` element with a class that opens before `marker` (`skip` moves further out). */
const classBefore = (html: string, marker: string, tag: 'span' | 'div' | 'button', skip = 0) => {
  const at = html.indexOf(marker);
  expect(at).toBeGreaterThan(-1);
  const opening = [...html.matchAll(new RegExp(`<${tag}\\b[^>]*\\bclass="([^"]*)"`, 'g'))].filter(
    (match) => match.index! < at,
  );
  return opening[opening.length - 1 - skip][1].split(/\s+/);
};

describe('answer header', () => {
  it('uses the RFP review panel instead of a generic grounding percentage for old RFPs', () => {
    auth.user = { is_admin: true };
    try {
      const html = render(answer({ source_type: 'rfp_generation', grounding_score: 0.01 }));
      expect(html).toContain('SAP BRIM RFP');
      expect(html).not.toContain('Low Evidence');
    } finally {
      auth.user = null;
    }
  });
  it.each([
    ['sprint_partial', 'Partial answer · SAP sources'],
    ['sprint_insufficient', 'Insufficient SAP evidence'],
  ] as const)('labels %s and keeps its SAP links available to admins', (sourceType, label) => {
    const message = answer({ source_type: sourceType, web_sources: [
      { title: 'SAP Help', url: 'https://help.sap.com/', domain: 'help.sap.com', snippet: 'Fixture evidence' },
    ] });
    auth.user = { is_admin: true };
    try {
      const html = render(message);
      expect(html).toContain(label);
      expect(html).toContain('Sources (1)');
      expect(html).not.toContain('Direct LLM Answer');
      auth.user = { is_admin: false };
      expect(render(message)).not.toContain('Sources (1)');
    } finally {
      auth.user = null;
    }
  });
  it('renders the Sources label and both count badges only for administrators', () => {
    const message = answer({
      citations: [{ document: 'Fixture guide', page: 1, score: 0.9, snippet: 'Fixture excerpt' }],
      web_sources: [{ title: 'Fixture help', url: 'https://help.sap.com/', domain: 'help.sap.com', snippet: 'Fixture help excerpt' }],
    });
    auth.user = { is_admin: false };
    try {
      expect(render(message)).not.toContain('Sources (2)');
      auth.user = { is_admin: true };
      const html = render(message);
      expect(html).toMatch(/<button[^>]*class="answer-sources [^"]*"[^>]*>.*?<span[^>]*>Sources \(2\)<\/span>/);
      expect(html).toMatch(/class="answer-sources-kb [^"]*">1 KB<\/span>/);
      expect(html).toMatch(/class="answer-sources-web [^"]*">1 Web<\/span>/);
      expect(render(answer())).toContain('Sources (0)');
      expect(render(message, true)).not.toContain('Sources (2)');
    } finally {
      auth.user = null;
    }
  });

  it('applies the user message colour to the bubble inside the shared chat canvas', () => {
    const user = render(answer({ role: 'user' }));
    expect(user).toContain('transition-colors bg-canvas');
    expect(user).toMatch(/class="prose-sap [^"]*\bbg-user-message\b[^"]*"/);
    expect(render(answer())).not.toContain('bg-user-message');
  });

  it('shows the question\'s copy/share/edit buttons only while the question is hovered or focused (like ChatGPT)', () => {
    const user = render(answer({ role: 'user' }));
    const row = user.match(/<div class="py-6 [^"]*">/)![0];
    expect(row).toContain('group/prompt');
    const bar = user.match(/<div class="([^"]*)"><button[^>]*aria-label="Copy prompt"/)![1].split(/\s+/);
    expect(bar).toEqual(expect.arrayContaining([
      'opacity-0', 'group-hover/prompt:opacity-100', 'focus-within:opacity-100', '[@media(hover:none)]:opacity-100',
    ]));
    // Answers keep their buttons visible.
    const reply = render(answer());
    expect(reply).not.toContain('group/prompt');
    expect(reply).not.toContain('group-hover/prompt');
    const replyBar = reply.match(/<div class="([^"]*)"><button[^>]*aria-label="Copy response"/)![1];
    expect(replyBar).not.toMatch(/\bopacity-0\b/);
  });

  it('draws no separator line between a question, its answer and the next question (like ChatGPT)', () => {
    for (const html of [render(answer({ role: 'user' })), render(answer())]) {
      const row = html.match(/<div class="py-6 [^"]*">/)![0];
      expect(row).not.toMatch(/\bborder-(b|t|y)\b/);
    }
  });

  it('shows the RC loader, ordered topic labels and original dots together before streaming text', () => {
    const html = render(answer({ content: '', token_usage: undefined }), true, 'Private admin stage', 'How do payment lots work?');
    const row = html.match(/<div role="status" class="[^"]*items-center[^"]*">(.*?)<\/div>/)?.[1];
    expect(html).toContain('thinking-indicator inline-flex items-center gap-[8px]');
    expect(row).toContain('<picture class="size-8 shrink-0">');
    expect(row).toMatch(/<source media="\(prefers-reduced-motion: reduce\)" srcSet="[^"]*signature-rc\.svg[^"]*"\/>/);
    expect(row).toMatch(/<img src="[^"]*signature-rc-loader\.svg[^"]*" alt="" class="size-full"\/>/);
    expect(row).toContain('inline-flex items-center gap-[6px]');
    expect(row).toContain('thinking-dots inline-flex shrink-0 items-center gap-[4px]');
    expect(row?.match(/>Processing<\/span>/g)).toHaveLength(1);
    expect(Array.from(row!.matchAll(/thinking-label-step" style="animation-delay:(\d+)ms">([^<]+)/g), ([, delay, text]) => [delay, text])).toEqual([
      ['0', 'SOM'], ['1900', 'CC'], ['3800', 'CI'], ['5700', 'FI-CA'],
    ]);
    expect(row).toContain('class="thinking-label-reduced">FI-CA</span>');
    expect(row?.match(/bg-orange-500 animate-bounce/g)).toHaveLength(3);
    expect(row?.match(/animation-duration:0\.9s;animation-delay:\d+ms/g)).toEqual([
      'animation-duration:0.9s;animation-delay:0ms',
      'animation-duration:0.9s;animation-delay:180ms',
      'animation-duration:0.9s;animation-delay:360ms',
    ]);
    expect(html).not.toContain('Private admin stage');
    expect(html).not.toContain('>RevClyra</span>');
    expect(html).not.toContain('clyptusap-icon.png');
    expect(html).not.toContain('shadow-orange-500/25');
    // Under the unchanged loader: the status line and the live token count, starting at zero.
    expect(html).not.toContain('Counting tokens…');
    expect(html).toMatch(/<\/div><div class="mt-1 flex flex-col gap-1 text-xs text-secondary select-none pl-10"><span>Generating response\.\.\.<\/span>/);
    expect(html).toMatch(/<span class="tabular-nums font-semibold text-ink">0<\/span><span>consumed<\/span>/);
    expect(html.indexOf('signature-rc-loader.svg')).toBeLessThan(html.indexOf('>consumed<'));
  });

  it('starts with a reveal even if generation is already reported on mount', () => {
    const html = render(answer({ content: '' }), true, undefined, 'How does invoicing work?', true);
    expect(html).toContain('class="thinking-label-reduced">CI</span>');
    expect(html.match(/class="thinking-label-step"/g)).toHaveLength(4);
  });

  it.each([
    ['Hello', 'Processing'], ['What is SAP Fiori?', 'SAP'], ['Explain end-to-end BRIM', 'BRIM'],
  ])('cycles for "%s" with "%s" as the final topic', (prompt, topic) => {
    const html = render(answer({ content: '' }), true, undefined, prompt);
    expect(html).toContain(`class="thinking-label-reduced">${topic}</span>`);
    expect(html.match(/class="thinking-label-step"/g)).toHaveLength(4);
    expect(html).not.toMatch(/>Thinking(?:\.\.\.)?</i);
  });

  it('keeps admin status in the row tooltip and switches to the static RC logo as soon as text streams', () => {
    auth.user = { is_admin: true };
    try {
      expect(render(answer({ content: '' }), true, 'Retrieving sources')).toContain('role="status" title="Retrieving sources"');
      expect(render(answer({ content: '' }), true, 'Thinking...')).toContain('role="status" title="Processing"');
      const streaming = render(answer({ token_usage: undefined }), true);
      expect(streaming).not.toContain('signature-rc-loader.svg');
      expect(streaming).toMatch(/<img src="[^"]*signature-rc\.svg[^"]*" alt="" class="size-8 shrink-0"\/>/);
      expect(streaming).not.toContain('clyptusap-icon.png');
      expect(streaming).toContain('RevClyra');
      expect(streaming).toContain('Convergent Invoicing groups billable items');
      expect(streaming).toContain('>consumed<'); // the live count stays while the text streams
      expect(streaming).not.toContain('pl-10');
      const historical = render(answer({ source_type: 'knowledge_base', grounding_score: 0.82 }));
      expect(historical).toMatch(/<img src="[^"]*signature-rc\.svg[^"]*" alt="" class="size-8 shrink-0"\/>/);
      expect(historical).not.toContain('signature-rc-loader.svg');
      expect(historical).not.toContain('clyptusap-icon.png');
      expect(historical).toContain('RevClyra');
      expect(historical).toContain('SAP Knowledge Base');
    } finally {
      auth.user = null;
    }
  });

  it('fades the original filled RC paths with the Signature pulse timing', () => {
    const filledPaths = (svg: string) => Array.from(
      svg.matchAll(/<path[^>]* d="([^"]+)" fill="([^"]+)"/g),
      ([, path, color]) => [path, color],
    );
    expect(filledPaths(animatedSignature)).toHaveLength(3);
    expect(filledPaths(animatedSignature)).toEqual(filledPaths(staticSignature));
    expect(animatedSignature).toContain('viewBox="0 0 100 100"');
    expect(animatedSignature).toContain('.c{animation:pulse 1.8s ease-in-out infinite}');
    expect(animatedSignature).toContain('.r{animation:pulse 1.8s .4s ease-in-out infinite}');
    expect(animatedSignature).toContain('.m{animation:pulse 1.8s .8s ease-in-out infinite}');
    expect(animatedSignature).toContain('@keyframes pulse{0%,100%{opacity:1}50%{opacity:.3}}');
    expect(animatedSignature).toContain('@media(prefers-reduced-motion:reduce){.c,.r,.m{animation:none}}');
    expect(animatedSignature).not.toMatch(/stroke-dash|transform:|filter:|shadow/);
    expect(staticSignature).not.toMatch(/<style\b|<animate\b|animation:/);
  });

  it('draws the RevClyra logo: orange R and C with the navy accent, no earlier teal artwork', () => {
    const fills = (svg: string) => Array.from(svg.matchAll(/fill="([^"]+)"/g), ([, color]) => color);
    for (const svg of [staticSignature, animatedSignature]) {
      expect(fills(svg)).toEqual(['#E64A00', '#E64A00', '#282A7A']);
      expect(svg).not.toMatch(/#073B3D|#A1CCB8|#FF6439/i);
    }
  });

  it.each([
    ['How do I create a subscription order?', 'SOM'],
    ['Explain rating and charging', 'CC'],
    ['What runs billing and invoicing in SAP BRIM?', 'CI'],
    ['How are payments posted in contract accounting?', 'FI-CA'],
    ['How do billing and payments fit together?', 'BRIM'],
    ['Walk me through end-to-end BRIM integration', 'BRIM'],
    ['What is Billing and Revenue Innovation Management?', 'BRIM'],
    ['How do I configure SAP Fiori?', 'SAP'],
    ['How do I extend an ABAP CDS view?', 'SAP'],
    ['Hello, tell me a bit about yourself', 'Processing'],
    ['[Attached: CI billing.pdf]\n\nHello', 'Processing'],
  ])('chooses the local display topic for "%s"', (prompt, topic) => {
    expect(thinkingTopic(prompt)).toBe(topic);
  });

  it('rebrands the assistant header without rewriting stored message text', () => {
    const stored = 'Clyptus.AI appears in this stored quotation.';
    const html = render(answer({ content: stored }));
    expect(html).toContain('>RevClyra</span>');
    expect(html).toContain(stored);
  });

  it('shows "Regeneration #n" as a one-line pill shaped like the other header badges', () => {
    const badge = classBefore(render(answer()), 'Regeneration #', 'span');
    expect(badge).toEqual(expect.arrayContaining(['rounded-full', 'px-2.5', 'gap-1.5', 'whitespace-nowrap', 'shrink-0']));
    expect(badge).not.toContain('rounded');
  });

  it('keeps the tokens-used badge level with the first line when the badges wrap', () => {
    const html = render(answer());
    // Row: top-aligned, so a second line of badges does not pull the right-hand badge down.
    expect(classBefore(html, '>RevClyra</span>', 'div', 1)).toContain('items-start');
    expect(classBefore(html, '>RevClyra</span>', 'div', 1)).not.toContain('items-center');
    // The name and the saved badge both sit in a 24px first line, centred the same way.
    expect(classBefore(html, '>RevClyra</span>', 'span')).toContain('leading-6');
    expect(html).toMatch(/<div class="flex h-6 shrink-0 items-center"><span title="[^"]*" aria-label="0.4k consumed/);
  });

  it('gives the admin grounding badge the same text size as the other badges', () => {
    // index.css sets button{font:inherit} outside any layer, which beats Tailwind's text size
    // utilities on a <button>; the size therefore goes on the label inside it.
    const html = renderToStaticMarkup(<GroundingScoreBadge score={0.82} verificationStatus="verified" />);
    const button = classBefore(html, 'Grounding:', 'button');
    expect(button).not.toContain('text-xs');
    expect(classBefore(html, 'Grounding:', 'span')).toEqual(expect.arrayContaining(['text-xs', 'font-semibold']));
  });

  it.each(['refusal', 'insufficient_evidence'] as const)(
    'shows no follow-ups, grounding badge or sources row on a declined %s answer',
    (sourceType) => {
      auth.user = { is_admin: true };
      try {
        const declined = answer({
          source_type: sourceType,
          follow_up_questions: ['What is Convergent Charging?'],
          grounding_score: 0.82,
          verification_status: 'verified',
        });
        const html = render(declined);
        expect(html).not.toContain('Recommended follow-up questions');
        expect(html).not.toContain('What is Convergent Charging?');
        expect(html).not.toContain('Grounding:');
        expect(html).not.toContain('Sources (');
        // Sanity: the same message shows the badge and sources once it is a normal grounded answer. Follow-up
        // suggestions were removed at the owner's request (2026-11-25) and never show, even on old stored answers.
        const grounded = render({ ...declined, source_type: 'knowledge_base' });
        expect(grounded).not.toContain('Recommended follow-up questions');
        expect(grounded).not.toContain('What is Convergent Charging?');
        expect(grounded).toContain('Grounding:');
        expect(grounded).toContain('Sources (');
      } finally {
        auth.user = null;
      }
    },
  );

  it('still shows the admin badges next to the regeneration badge', () => {
    auth.user = { is_admin: true };
    try {
      const html = render(answer({ source_type: 'knowledge_base', grounding_score: 0.82, verification_status: 'verified' }));
      expect(html.indexOf('Regeneration #')).toBeLessThan(html.indexOf('Grounding:'));
    } finally {
      auth.user = null;
    }
  });
});
