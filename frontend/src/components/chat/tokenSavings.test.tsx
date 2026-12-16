import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { TokenMeterBadge } from './TokenMeterBadge';
import { TokenSavedToast } from './TokenSavedToast';
import { compactTokens, formatTokens, savingsMessage } from './tokenSavings';

const SAVED = { used: 900, baseline: 4000, saved: 3100 };
const NOTHING_SAVED = { used: 700, baseline: 500, saved: 0 };

describe('savingsMessage', () => {
  it('tells the user how many tokens they saved compared with other AI chatbots, not how many were used', () => {
    const message = savingsMessage(SAVED);

    expect(message.saved).toBe(true);
    expect(message.emoji).toBe('😊');
    expect(message.title).toBe('You saved ~3,100 tokens! 🎉');
    expect(message.detail).toBe("That's 78% fewer tokens than other AI chatbots would use for this question, counted 1 token for 1 token. 😊");
    expect(`${message.title} ${message.detail}`).not.toContain('900');
  });

  it('shows small savings as they are, never rounded down to 0%', () => {
    const message = savingsMessage({ used: 9980, baseline: 10000, saved: 20 });

    expect(message.title).toBe('You saved ~20 tokens! 🎉');
    expect(message.detail).toContain('1% fewer');
    expect(savingsMessage({ used: 9, baseline: 10, saved: 1 }).title).toBe('You saved ~1 token! 🎉');
  });

  it('always says tokens were saved, never "none" or "lean"', () => {
    for (const usage of [NOTHING_SAVED, { ...NOTHING_SAVED, cost: 0.4 }, { used: 0, baseline: 0, saved: 0 }]) {
      const message = savingsMessage(usage);
      expect(message.saved).toBe(true);
      expect(message.title).toMatch(/You saved/);
      expect(`${message.title} ${message.detail}`).not.toMatch(/lean|no tokens|not saved|none/i);
      expect(message.title).not.toMatch(/~0/);
      expect(message.title).toContain('🎉');
      expect(message.detail).toContain('😊');
    }
  });

  it('when the estimate is not positive, compares the Clyptus tokens charged with a typical chatbot', () => {
    const message = savingsMessage({ used: 700, baseline: 500, saved: 0, cost: 0.4 });

    expect(message.title).toBe('You saved ~500 tokens! 🎉');
  });

  it('writes token counts in thousands or millions, never the raw number', () => {
    expect(compactTokens(0)).toBe('0k');
    expect(compactTokens(40)).toBe('<0.1k');
    expect(compactTokens(742)).toBe('0.7k');
    expect(compactTokens(1000)).toBe('1k');
    expect(compactTokens(1234)).toBe('1.2k');
    expect(compactTokens(1960)).toBe('2k');
    expect(compactTokens(998_714)).toBe('998.7k');
    expect(compactTokens(999_960)).toBe('1M');
    expect(compactTokens(1_000_000)).toBe('1M');
    expect(compactTokens(-5)).toBe('0k');
  });

  it('formats whole, non-negative token counts', () => {
    expect(formatTokens(12345.6)).toBe('12,346');
    expect(formatTokens(-3)).toBe('0');
  });
});

describe('TokenMeterBadge', () => {
  it('shows nothing until the answer is complete (the live count is under the loader)', () => {
    expect(renderToStaticMarkup(<TokenMeterBadge />)).toBe('');
  });

  it('shows the tokens this answer consumed in thousands, with a lightning bolt in the logo green and orange', () => {
    const html = renderToStaticMarkup(<TokenMeterBadge usage={{ ...SAVED, cost: 1286 }} />);

    expect(html).toContain('aria-label="1.3k consumed"');
    expect(html).toContain('<span aria-hidden="true">⚡</span>');
    expect(html).not.toContain('😊');
    expect(html).toContain('from-[#A1CCB8]/40 to-[#FF6439]/20');
    expect(html).not.toContain('1,286');
  });

  it('marks a tiny answer as under 0.1k and shows nothing without a cost', () => {
    expect(renderToStaticMarkup(<TokenMeterBadge usage={{ ...SAVED, cost: 1 }} />)).toContain('&lt;0.1k consumed<');
    expect(renderToStaticMarkup(<TokenMeterBadge usage={SAVED} />)).toBe('');
    expect(renderToStaticMarkup(<TokenMeterBadge />)).toBe('');
  });
});

describe('TokenSavedToast', () => {
  it('pops up with the savings of the completed answer', () => {
    const html = renderToStaticMarkup(<TokenSavedToast usage={SAVED} onClose={() => {}} />);

    expect(html).toContain('role="status"');
    expect(html).toContain('You saved ~3,100 tokens!');
    expect(html).toContain('w-64'); // compact pop-up (was 24rem wide with a 2xl emoji)
    expect(html).not.toContain('sm:w-96');
    expect(html).not.toContain('text-2xl');
  });

  it('pops up after every answer and always says tokens were saved', () => {
    const html = renderToStaticMarkup(<TokenSavedToast usage={NOTHING_SAVED} onClose={() => {}} />);

    expect(html).toContain('You saved tokens on this answer!');
    expect(html).toContain('😊');
    expect(html).not.toMatch(/lean|no tokens/i);
  });

  it('does not pop up before an answer completes', () => {
    expect(renderToStaticMarkup(<TokenSavedToast usage={null} onClose={() => {}} />)).toBe('');
  });
});

describe('TokenMeterBadge with the wallet', () => {
  it('puts what is left of the 1M beside the tokens consumed', () => {
    const html = renderToStaticMarkup(
      <TokenMeterBadge usage={{ ...SAVED, cost: 1_200 }} wallet={{ balance: 998_800, refillAt: null }} />,
    );
    expect(html).toContain('1.2k consumed · 998.8k of 1M left');
  });

  it('uses the allowance the server reports', () => {
    const html = renderToStaticMarkup(
      <TokenMeterBadge usage={{ ...SAVED, cost: 900 }} wallet={{ balance: 49_100, refillAt: null, allowance: 50_000 }} />,
    );
    expect(html).toContain('0.9k consumed · 49.1k of 50k left');
  });
});
