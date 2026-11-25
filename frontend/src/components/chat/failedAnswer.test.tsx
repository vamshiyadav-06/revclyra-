import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import type { Message } from '../../types';

const auth = vi.hoisted(() => ({ user: null as { is_admin: boolean } | null }));
vi.mock('../../context/AuthContext', () => ({ useAuth: () => auth }));

const { ChatMessage } = await import('./ChatMessage');

const failed = (source_type: Message['source_type'], content: string): Message => ({
  id: 'err-1',
  chat_id: 'c1',
  role: 'assistant',
  content,
  source_type,
  created_at: '2026-11-25T10:00:00Z',
  citations: [],
  web_sources: [],
});

const render = (message: Message) =>
  renderToStaticMarkup(
    <MemoryRouter>
      <ChatMessage message={message} onRegenerate={() => {}} />
    </MemoryRouter>,
  );

describe('a failed or stopped answer shows only the answer text, with no extra banner', () => {
  it.each([
    ['error', 'The assistant could not generate an answer right now. Please try again.'],
    ['interrupted', 'Partial answer text'],
  ] as const)('%s answer: no "Generation interrupted." box and no Retry button', (sourceType, content) => {
    const html = render(failed(sourceType, content));
    expect(html).toContain(content);
    expect(html).not.toContain('Generation interrupted.');
    expect(html).not.toContain('>Retry<');
  });
});
