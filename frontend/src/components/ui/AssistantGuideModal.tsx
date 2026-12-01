import React from 'react';
import { X, ExternalLink, BookOpen, Layers, CheckCircle, Zap, Shield, Sparkles } from 'lucide-react';
import { useNavigate } from 'react-router-dom';

interface AssistantGuideModalProps {
  isOpen: boolean;
  onClose: () => void;
}

export const AssistantGuideModal: React.FC<AssistantGuideModalProps> = ({ isOpen, onClose }) => {
  const navigate = useNavigate();

  if (!isOpen) return null;

  return (
    <div className="modal-backdrop" onClick={onClose} role="dialog" aria-modal="true">
      <div
        className="w-full max-w-xl bg-panel border border-divider rounded-2xl p-6 shadow-2xl text-ink relative animate-in fade-in zoom-in-95 duration-200"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-start justify-between pb-4 border-b border-divider">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-orange-100 flex items-center justify-center text-accent-text">
              <Sparkles className="w-5 h-5" />
            </div>
            <div>
              <h2 className="text-base font-bold text-ink tracking-tight flex items-center gap-2">
                <span>SAP + BRIM Assistant</span>
                <span className="text-[10px] px-2 py-0.5 rounded-full bg-orange-500/15 text-accent-text border border-orange-500/30 font-semibold">
                  v2.0 Enterprise
                </span>
              </h2>
              <p className="text-xs text-secondary mt-0.5">
                Specialized AI knowledge engine for SAP Billing and Revenue Innovation Management
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="p-1.5 rounded-lg text-secondary hover:text-ink hover:bg-hover transition cursor-pointer"
            aria-label="Close modal"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Core Modules Grid */}
        <div className="mt-4">
          <div className="text-[11px] font-bold text-secondary uppercase tracking-wider mb-2.5 flex items-center gap-1.5">
            <Layers className="w-3.5 h-3.5 text-accent-text" />
            <span>Supported Architecture Modules</span>
          </div>
          <div className="grid grid-cols-2 gap-2 text-xs">
            <div className="p-3 rounded-xl bg-panel border border-divider">
              <strong className="text-accent-text block mb-1">SOM</strong>
              <p className="text-secondary text-[11px] leading-relaxed">
                Subscription Order Management: Provider orders, provider contracts, and master agreements.
              </p>
            </div>
            <div className="p-3 rounded-xl bg-panel border border-divider">
              <strong className="text-accent-text block mb-1">CC</strong>
              <p className="text-secondary text-[11px] leading-relaxed">
                Convergent Charging: Real-time rating, allowances, charging logic, and charge plans.
              </p>
            </div>
            <div className="p-3 rounded-xl bg-panel border border-divider">
              <strong className="text-accent-text block mb-1">CI</strong>
              <p className="text-secondary text-[11px] leading-relaxed">
                Convergent Invoicing: Billable Items (BITs), Consumption Items (CITs), and invoicing.
              </p>
            </div>
            <div className="p-3 rounded-xl bg-panel border border-divider">
              <strong className="text-accent-text block mb-1">FI-CA</strong>
              <p className="text-secondary text-[11px] leading-relaxed">
                Contract Accounts A/R & A/P: High-volume billing, clearing, payments, and open item mgmt.
              </p>
            </div>
          </div>
        </div>

        {/* Quick Capabilities */}
        <div className="mt-4 p-3 rounded-xl bg-panel border border-divider text-xs">
          <div className="text-[11px] font-bold text-ink dark:text-secondary uppercase tracking-wider mb-2 flex items-center gap-1.5">
            <Zap className="w-3.5 h-3.5 text-amber-700 dark:text-amber-400" />
            <span>How to Get the Best Answers</span>
          </div>
          <ul className="space-y-1.5 text-ink dark:text-secondary text-[11px]">
            <li className="flex items-center gap-2">
              <CheckCircle className="w-3 h-3 text-emerald-700 dark:text-emerald-400 shrink-0" />
              <span>Ask detailed technical questions (e.g., T-codes, SPRO paths, table structures).</span>
            </li>
            <li className="flex items-center gap-2">
              <CheckCircle className="w-3 h-3 text-emerald-700 dark:text-emerald-400 shrink-0" />
              <span>Ask contextual follow-up questions to drill into specific steps or components.</span>
            </li>
            <li className="flex items-center gap-2">
              <Shield className="w-3 h-3 text-cyan-400 shrink-0" />
              <span>Every response is claim-verified against indexed official documentation.</span>
            </li>
          </ul>
        </div>

        {/* Actions / Links */}
        <div className="mt-5 pt-4 border-t border-divider flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-xs">
            <button
              onClick={() => {
                onClose();
                navigate('/how-it-works');
              }}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-ink dark:text-secondary hover:text-ink bg-panel hover:bg-hover border border-divider transition cursor-pointer"
            >
              <BookOpen className="w-3.5 h-3.5 text-accent-text" />
              <span>How It Works</span>
            </button>
            <a
              href="https://help.sap.com/docs/"
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-ink dark:text-secondary hover:text-ink bg-panel hover:bg-hover border border-divider transition cursor-pointer"
            >
              <ExternalLink className="w-3.5 h-3.5 text-cyan-400" />
              <span>SAP Help Portal</span>
            </a>
          </div>
          <button
            onClick={onClose}
            className="px-4 py-1.5 rounded-lg bg-primary hover:bg-primary-hover text-on-primary font-semibold text-xs transition cursor-pointer shadow-xs"
          >
            Got it
          </button>
        </div>
      </div>
    </div>
  );
};
