import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { markHtmlBreaks, remarkHtmlBreaks } from './htmlBreaks';
import { repairCollapsedMarkdown } from './repairMarkdown';
import { GeneratedFileLink } from './GeneratedFileLink';
import { generatedFileId } from './messageUtils';

/**
 * Renders an answer's Markdown the way the chat does: images suppressed (F-10), only http(s)/mailto
 * links kept and opened safely, tables and code blocks scroll horizontally. Shared by the chat and
 * the organisation knowledge hub so saved answers look exactly like they did in the conversation.
 */
export function AnswerMarkdown({ content }: { content: string }) {
  return (
    <ReactMarkdown
      skipHtml
      remarkPlugins={[remarkGfm, remarkHtmlBreaks]}
      components={{
        img: () => null,
        a: ({ href, children }) => {
          const fileId = generatedFileId(href);
          if (fileId) {
            const filename = (Array.isArray(children) ? children.join('') : String(children ?? '')).trim() || 'document';
            return <GeneratedFileLink fileId={fileId} filename={filename} />;
          }
          const safe = href && /^(https?:|mailto:)/i.test(href);
          return safe ? <a href={href} target="_blank" rel="noopener noreferrer nofollow">{children}</a> : <>{children}</>;
        },
        table: ({ node: _node, ...props }) => (
          <div className="overflow-x-auto my-3 border border-divider rounded-xl bg-panel dark:bg-canvas">
            <table className="min-w-full divide-y divide-divider text-left text-xs" {...props} />
          </div>
        ),
        th: ({ node: _node, ...props }) => (
          <th className="px-3 py-2 bg-hover dark:bg-panel font-semibold text-ink border-b border-divider" {...props} />
        ),
        td: ({ node: _node, ...props }) => (
          <td className="px-3 py-2 border-t border-divider text-ink dark:text-secondary" {...props} />
        ),
        pre: ({ node: _node, ...props }) => (
          <div className="overflow-x-auto rounded-xl bg-panel dark:bg-canvas p-3.5 my-2 border border-divider">
            <pre {...props} />
          </div>
        ),
        code: ({ node: _node, className, children, ...props }) => {
          const isInline = !className;
          return isInline ? (
            <code className="px-1.5 py-0.5 rounded bg-orange-50 dark:bg-panel text-accent-text font-mono text-[12px] border border-orange-200 dark:border-orange-500/25" {...props}>
              {children}
            </code>
          ) : (
            <code className={className} {...props}>
              {children}
            </code>
          );
        },
      }}
    >
      {markHtmlBreaks(repairCollapsedMarkdown(content))}
    </ReactMarkdown>
  );
}
