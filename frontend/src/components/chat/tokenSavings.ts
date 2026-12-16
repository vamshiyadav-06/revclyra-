import type { Message, TokenSavingsSummary, TokenUsage } from '../../types';

/** Shown on hover: what the figures are and what the saving is compared with. */
export const TOKEN_ESTIMATE_NOTE =
  'Tokens used are the AI model\'s own count of the input and output tokens for this answer. The saving is ' +
  'estimated at about 4 characters per token: a typical AI chatbot resends the whole conversation and every ' +
  'matching passage with each question; RevClyra sends only the best passages and a short summary.';

export const formatTokens = (tokens: number): string => Math.max(0, Math.round(tokens)).toLocaleString('en-US');

export const tokensLabel = (tokens: number): string =>
  `~${formatTokens(tokens)} ${Math.round(tokens) === 1 ? 'token' : 'tokens'}`;

const oneDecimal = (value: number) => value.toFixed(1).replace(/\.0$/, '');

/** A token count in thousands or millions, never the raw number: "0.7k", "1.2k", "2k", "998.7k", "1M".
 *  A small non-zero count reads "<0.1k" rather than "0k". */
export const compactTokens = (tokens: number): string => {
  const n = Math.max(0, Math.round(Number.isFinite(tokens) ? tokens : 0));
  if (n === 0) return '0k';
  const thousands = Math.round(n / 100) / 10;
  if (thousands === 0) return '<0.1k';
  if (thousands < 1000) return `${oneDecimal(thousands)}k`;
  return `${oneDecimal(Math.round(n / 100_000) / 10)}M`;
};

/** The free tokens an answer cost (the tokens it consumed): "286 tokens", "1 token", "1,290 tokens". */
export const formatTokenCost = (cost: number): string => {
  const rounded = Math.max(0, Math.round(cost));
  return `${rounded.toLocaleString('en-US')} ${rounded === 1 ? 'token' : 'tokens'}`;
};

export interface SavingsMessage {
  saved: boolean;
  emoji: string;
  title: string;
  detail: string;
}

/**
 * What the popup says after every answer: always a saving, never "none". The saving is the estimate against
 * a typical chatbot; when that estimate is not positive, it is the answer's cost in Clyptus tokens (the
 * 0 to 1 the user was charged) against the tokens the same question takes in a typical chatbot.
 */
export const savingsMessage = (usage: TokenUsage): SavingsMessage => {
  const baseline = Math.max(0, usage.baseline);
  const charged = typeof usage.cost === 'number' ? usage.cost : null;
  const saved = usage.saved > 0 ? usage.saved : charged !== null ? Math.max(0, Math.round(baseline - charged)) : 0;
  if (saved > 0) {
    const percent = baseline > 0 ? Math.min(99, Math.max(1, Math.round((saved / baseline) * 100))) : 0;
    return {
      saved: true,
      emoji: '😊',
      title: `You saved ${tokensLabel(saved)}! 🎉`,
      detail: percent
        ? `That's ${percent}% fewer tokens than other AI chatbots would use for this question, counted 1 token for 1 token. 😊`
        : 'Fewer tokens than other AI chatbots would use for this question, counted 1 token for 1 token. 😊',
    };
  }
  return {
    saved: true,
    emoji: '😊',
    title: 'You saved tokens on this answer! 🎉',
    detail: 'RevClyra uses fewer tokens than other AI chatbots for the same question. 😊',
  };
};

/** Tokens saved by the answers in one chat (only answers with stored figures count). */
export const chatSavings = (messages: Message[]): number =>
  messages.reduce(
    (total, message) => total + (message.role === 'assistant' ? Math.max(0, message.token_usage?.saved ?? 0) : 0),
    0,
  );

/** The Settings total. Like the popup, a saving is never shown as 0. */
export const accountSavingsText = (summary: TokenSavingsSummary): { headline: string; detail: string } => {
  if (summary.saved <= 0) {
    return {
      headline: 'No tokens saved yet',
      detail: summary.answers > 0
        ? 'Savings grow as your conversations get longer.'
        : 'Your savings appear here after your first answers.',
    };
  }
  const percent = summary.baseline > 0 ? Math.max(1, Math.round((summary.saved / summary.baseline) * 100)) : 0;
  const answers = `${summary.answers} ${summary.answers === 1 ? 'answer' : 'answers'}`;
  return {
    headline: `${tokensLabel(summary.saved)} saved`,
    detail: percent
      ? `Across ${answers} · ${percent}% fewer tokens than other AI chatbots would use.`
      : `Across ${answers}.`,
  };
};
