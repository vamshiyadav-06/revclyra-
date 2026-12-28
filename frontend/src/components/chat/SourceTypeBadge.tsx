import React from 'react';
import { Database, Globe, Layers, AlertCircle, Sparkles, GitBranch, FileText, Zap } from 'lucide-react';
import type { Message } from '../../types';

interface SourceTypeBadgeProps {
  sourceType?: Message['source_type'];
}

export const SourceTypeBadge: React.FC<SourceTypeBadgeProps> = ({ sourceType }) => {
  if (!sourceType) return null;

  if (sourceType === 'attached_document') {
    return (
      <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-medium bg-surface-alt text-ink border border-control/50">
        <FileText className="w-3 h-3 text-secondary" />
        <span>Attached Document Analysis</span>
      </span>
    );
  }

  if (sourceType === 'rfp_generation') {
    return (
      <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-medium bg-accent-soft text-accent-text border border-primary/30">
        <FileText className="w-3 h-3" />
        <span>SAP BRIM RFP</span>
      </span>
    );
  }

  if (sourceType === 'conversational') {
    return (
      <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-medium bg-success-soft text-success border border-success/30">
        <Sparkles className="w-3 h-3 text-success" />
        <span>SAP BRIM Assistant</span>
      </span>
    );
  }

  if (sourceType === 'interrupted') {
    return (
      <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-medium bg-warning-soft text-warning border border-warning/30">
        <AlertCircle className="w-3 h-3 text-warning" />
        <span>Generation Paused</span>
      </span>
    );
  }

  if (sourceType === 'unavailable') {
    return (
      <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-medium bg-warning-soft text-warning border border-warning/30">
        <AlertCircle className="w-3 h-3 text-warning" />
        <span>Response unavailable</span>
      </span>
    );
  }

  if (sourceType === 'sprint_partial' || sourceType === 'sprint_insufficient') {
    return (
      <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-medium bg-warning-soft text-warning border border-warning/30">
        <AlertCircle className="w-3 h-3" />
        <span>{sourceType === 'sprint_partial' ? 'Partial answer · SAP sources' : 'Insufficient SAP evidence'}</span>
      </span>
    );
  }

  if (sourceType === 'sprint') {
    return (
      <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-medium bg-accent-soft text-accent-text border border-primary/30">
        <Zap className="w-3 h-3 text-accent-text" />
        <span>Direct LLM Answer</span>
      </span>
    );
  }

  if (sourceType === 'llm_knowledge') {
    return (
      <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-medium bg-warning-soft text-warning border border-warning/30">
        <AlertCircle className="w-3 h-3 text-warning" />
        <span>AI Knowledge (no source found)</span>
      </span>
    );
  }

  if (sourceType === 'knowledge_base') {
    return (
      <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-medium bg-accent-soft text-accent-text border border-primary/30">
        <Database className="w-3 h-3 text-accent-text" />
        <span>SAP Knowledge Base</span>
      </span>
    );
  }

  if (sourceType === 'web') {
    return (
      <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-medium bg-panel text-ink border border-control/50">
        <Globe className="w-3 h-3 text-secondary" />
        <span>SAP Documentation (help.sap.com)</span>
      </span>
    );
  }

  if (sourceType === 'github_repo') {
    return (
      <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-medium bg-surface-alt text-ink border border-divider">
        <GitBranch className="w-3 h-3" />
        <span>GitHub SAP Repository</span>
      </span>
    );
  }

  if (sourceType === 'combined') {
    return (
      <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-medium bg-surface-strong text-accent-text border border-primary/20">
        <Layers className="w-3 h-3 text-accent-text" />
        <span>Multi-Source Grounded</span>
      </span>
    );
  }

  if (sourceType === 'refusal') {
    return (
      <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-medium bg-error-soft text-error border border-error/30">
        <AlertCircle className="w-3 h-3 text-error" />
        <span>SAP Scope Guardrail</span>
      </span>
    );
  }

  return null;
};
