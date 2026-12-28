import React from 'react';
import { Zap } from 'lucide-react';
import { nextChatMode, type ChatMode } from '../../types';

interface ModeToggleProps {
  mode: ChatMode;
  onModeChange: (mode: ChatMode) => void;
}

/**
 * The RAG pipeline is the default; this button switches to the direct configured LLM path.
 * Styled like ChatGPT's Think button: a borderless pill beside the voice button, tinted while on.
 */
export const ModeToggle: React.FC<ModeToggleProps> = ({ mode, onModeChange }) => {
  const direct = mode === 'sprint';
  return (
    <button
      type="button"
      aria-pressed={direct}
      aria-label="High mode"
      title={direct ? 'High is on: direct responses from the configured LLM. Click to return to the RAG Pipeline.' : 'Turn on High for a direct response from the configured LLM (the RAG Pipeline is the default).'}
      onClick={() => onModeChange(nextChatMode(mode))}
      className={`inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-full px-2.5 transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus ${
        direct
          ? 'bg-accent-soft text-accent-text hover:bg-accent-soft'
          : 'text-secondary hover:bg-hover hover:text-ink'
      }`}
    >
      <Zap aria-hidden="true" strokeWidth={2.5} className="text-orange-500 h-4 w-4" />
      {/* Sized on the span: the global button{font:inherit} rule overrides font-size classes on the button. */}
      <span className="text-[13px] font-medium leading-none">High</span>
    </button>
  );
};
