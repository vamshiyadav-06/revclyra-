import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import { ChatRowActions } from './ChatRowActions';

describe('chat row actions', () => {
  it.each([[false, 'Pin chat'], [true, 'Unpin chat']] as const)('keeps the pin control beside the overflow trigger (pinned=%s)', (pinned, label) => {
    const html = renderToStaticMarkup(
      <ChatRowActions pinned={pinned} onTogglePin={vi.fn()} onRename={vi.fn()} onDelete={vi.fn()} />,
    );
    expect(html.match(/<button/g)).toHaveLength(2);
    expect(html.indexOf(`aria-label="${label}"`)).toBeLessThan(html.indexOf('aria-label="More chat actions"'));
    expect(html).toContain('aria-haspopup="menu" aria-expanded="false"');
    expect(html).not.toMatch(/Rename chat|Delete chat/);
  });
});
