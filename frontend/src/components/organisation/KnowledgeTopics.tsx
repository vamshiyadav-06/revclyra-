import { useState } from 'react';
import { ChevronDown, FileText, List } from 'lucide-react';
import type { KnowledgeCategory } from '../../types';

interface KnowledgeTopicsProps {
  categories: KnowledgeCategory[];
  allCount: number;
  activeCategory: string;
  onSelectCategory: (key: string) => void;
  nested?: boolean;
  topicSelected?: boolean;
  onTopicActivate?: () => void;
  onTopicSelected?: () => void;
}

export function KnowledgeTopics({ categories, allCount, activeCategory, onSelectCategory, nested, topicSelected, onTopicActivate, onTopicSelected }: KnowledgeTopicsProps) {
  const [expanded, setExpanded] = useState(false);
  const rowClass = nested ? 'adm-nav-link org-console-disclosure' : 'org-topic-btn';
  const allTopics = (
    <button
      type="button"
      className={rowClass}
      aria-current={activeCategory === '' ? 'true' : undefined}
      data-active={topicSelected && activeCategory === '' ? 'true' : undefined}
      aria-expanded={nested ? expanded : undefined}
      aria-controls={nested ? 'org-console-topic-list' : undefined}
      onClick={() => {
        onSelectCategory('');
        onTopicActivate?.();
        if (nested) setExpanded((value) => !value);
      }}
    >
      {nested && <List size={16} strokeWidth={2} aria-hidden="true" className="adm-nav-icon" />}
      <span className={nested ? 'adm-nav-label' : undefined}>All topics</span>
      <span className="org-topic-count">{allCount}</span>
      {nested && <ChevronDown size={14} aria-hidden="true" className="adm-nav-chevron" />}
    </button>
  );
  const topics = categories.map((category) => (
    <button
      type="button"
      key={category.key}
      className={rowClass}
      aria-current={activeCategory === category.key ? 'true' : undefined}
      data-active={topicSelected && activeCategory === category.key ? 'true' : undefined}
      onClick={() => {
        onSelectCategory(category.key);
        onTopicActivate?.();
        onTopicSelected?.();
      }}
    >
      {nested && <FileText size={16} strokeWidth={2} aria-hidden="true" className="adm-nav-icon" />}
      <span className={nested ? 'adm-nav-label' : undefined}>{category.label}</span>
      <span className="org-topic-count">{category.count}</span>
    </button>
  ));

  if (nested) {
    return (
      <div className="org-console-topics org-console-subnav" role="group" aria-label="Knowledge topics">
        {allTopics}
        <div id="org-console-topic-list" className="org-console-subnav" hidden={!expanded}>{topics}</div>
      </div>
    );
  }

  return (
    <nav className="org-topic-nav" aria-label="Knowledge topics">
      <span className="org-topic-nav-title">Topics</span>
      {allTopics}
      {topics}
    </nav>
  );
}
