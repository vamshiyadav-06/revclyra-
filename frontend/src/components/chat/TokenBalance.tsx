import React from 'react';
import { OUT_OF_TOKENS_MESSAGE, TOKEN_ALLOWANCE, refillText, type TokenWallet } from './tokenWallet';

const fmt = (n: number) => n.toLocaleString('en-US', { maximumFractionDigits: 3 });

/** The token wallet (individual accounts), shown above the message box: what is left of the allowance and
 *  when it refills. Null means the account is not metered. */
export const TokenBalance: React.FC<{ wallet: TokenWallet | null; now?: number }> = ({ wallet, now }) => {
  if (wallet === null) return null;
  const empty = wallet.balance <= 0;
  const refill = refillText(wallet.refillAt, now);
  return (
    <p
      role="status"
      className={`mx-auto mb-2 w-fit px-3 py-1 rounded-full text-[11px] font-medium tabular-nums select-none border ${
        empty
          ? 'bg-rose-50 dark:bg-rose-950/40 text-rose-800 dark:text-rose-300 border-rose-200 dark:border-rose-800/50'
          : 'bg-orange-50 dark:bg-orange-950/30 text-accent-text border-orange-200 dark:border-orange-800/50'
      }`}
    >
      {empty ? OUT_OF_TOKENS_MESSAGE : `${fmt(wallet.balance)} of ${fmt(TOKEN_ALLOWANCE)} tokens left`}
      {refill ? ` · refills ${refill}` : ''}
    </p>
  );
};
