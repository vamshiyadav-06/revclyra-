import React from 'react';
import type { TokenUsage } from '../../types';
import { TOKEN_ESTIMATE_NOTE, compactTokens } from './tokenSavings';
import { refillText, walletAllowance, type TokenWallet } from './tokenWallet';

interface TokenMeterBadgeProps {
  /** Final figures once the answer is complete. */
  usage?: TokenUsage;
  /** Tokens left of the allowance after this answer (latest answer only). */
  wallet?: TokenWallet | null;
}

const badgeClass =
  'inline-flex items-center gap-1.5 shrink-0 px-2.5 py-0.5 rounded-full text-[11px] font-medium border shadow-sm select-none ' +
  // The logo's colours: mint green (#A1CCB8) into orange (#FF6439), dark-teal (#073B3D) text.
  'bg-gradient-to-r from-[#A1CCB8]/40 to-[#FF6439]/20 dark:from-[#A1CCB8]/20 dark:to-[#FF6439]/20 ' +
  'text-[#073B3D] dark:text-[#A1CCB8] border-[#A1CCB8] dark:border-[#A1CCB8]/40';

/** Answer header badge opposite "RevClyra": the tokens this answer consumed (the AI model's own input plus
 *  output count, or the charged figure) in thousands, and what is left of the allowance. While the answer streams, the live count is
 *  shown under the loading animation instead (TokenConsumedCounter). The comparison with other chatbots stays
 *  in the pop-up after each answer. */
export const TokenMeterBadge: React.FC<TokenMeterBadgeProps> = ({ usage, wallet }) => {
  if (typeof usage?.cost !== 'number') return null;
  const used = `${compactTokens(usage.cost)} consumed`;
  const refill = wallet ? refillText(wallet.refillAt) : null;
  const left = wallet
    ? ` · ${compactTokens(wallet.balance)} of ${compactTokens(walletAllowance(wallet))} left${refill ? `, refills ${refill}` : ''}`
    : '';
  const text = `${used}${left}`;
  return (
    <span title={TOKEN_ESTIMATE_NOTE} aria-label={text} className={badgeClass}>
      <span aria-hidden="true">⚡</span>
      <span aria-hidden="true" className="tabular-nums font-semibold">{text}</span>
    </span>
  );
};
