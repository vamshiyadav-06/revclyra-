import React from 'react';
import { ShieldAlert } from 'lucide-react';
import { BrandMark } from '../navbar/BrandLogo';
import { BRAND_NAME } from '../../brand';

/** Empty-chat welcome: the greeting, what RevClyra answers, and the safety note. The mode switch lives in the composer. */
export const WelcomeScreen: React.FC = () => {
  return (
    <div className="chat-welcome mx-auto w-full max-w-2xl px-4 py-6 text-center">
      <BrandMark className="mx-auto mb-3 size-11" />
      <h1 className="text-2xl font-bold tracking-tight text-ink sm:text-3xl">
        Welcome to {BRAND_NAME}
      </h1>
      <p className="mx-auto max-w-md pt-2 text-sm leading-relaxed text-secondary">
        Ask about SAP and SAP BRIM: configuration, transactions, processes and troubleshooting.
      </p>
      <p className="mx-auto max-w-xl pt-5 text-xs text-secondary">
        <ShieldAlert size={13} aria-hidden="true" className="mr-1.5 inline-block align-[-2px] text-accent-text" />
        AI answers can contain mistakes. Test configuration changes in a non-production system first.
      </p>
    </div>
  );
};
