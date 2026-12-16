export const OUT_OF_TOKENS_MESSAGE = 'You have used all your tokens.';
/** The allowance every account is topped back up to (backend TOKEN_ALLOWANCE); servers report their own. */
export const TOKEN_ALLOWANCE = 1_000_000;

export interface TokenWallet {
  balance: number;
  /** ISO time of the next refill, when the server has set one. */
  refillAt?: string | null;
  /** The allowance the server tops the wallet up to; TOKEN_ALLOWANCE when an older server omits it. */
  allowance?: number;
}

export const walletAllowance = (wallet: TokenWallet): number =>
  typeof wallet.allowance === 'number' && wallet.allowance > 0 ? wallet.allowance : TOKEN_ALLOWANCE;

/** "in 2 days", "in 5 hours", "soon": how long until the wallet is topped up again. */
export const refillText = (refillAt: string | null | undefined, now: number = Date.now()): string | null => {
  if (!refillAt) return null;
  // The server stores UTC without a zone suffix.
  const time = Date.parse(/[zZ]|[+-]\d\d:?\d\d$/.test(refillAt) ? refillAt : `${refillAt}Z`);
  if (Number.isNaN(time)) return null;
  const hours = Math.ceil((time - now) / 3_600_000);
  if (hours <= 1) return 'soon';
  if (hours < 24) return `in ${hours} hours`;
  const days = Math.ceil(hours / 24);
  return `in ${days} ${days === 1 ? 'day' : 'days'}`;
};

/** The latest wallet the server reported per user, so it survives leaving and re-opening the chat page. */
const lastKnown = new Map<string, TokenWallet>();
export const rememberTokenWallet = (userId: string, wallet: TokenWallet): void => void lastKnown.set(userId, wallet);
export const recallTokenWallet = (
  user: { id: string; token_balance?: number; token_refill_at?: string | null; token_allowance?: number } | null,
): TokenWallet | null => {
  if (!user) return null;
  const known = lastKnown.get(user.id);
  if (known) return known;
  return typeof user.token_balance === 'number'
    ? { balance: user.token_balance, refillAt: user.token_refill_at, allowance: user.token_allowance }
    : null;
};
