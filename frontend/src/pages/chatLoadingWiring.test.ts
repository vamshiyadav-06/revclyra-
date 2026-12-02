import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

// The repo has no DOM test library, so the race guarantees live in the pure helpers (chatLoading.test.ts,
// chatListLoader.test.ts). These checks make sure the screens keep using them (audit FE-21, FE-22).
const source = (file: string) => readFileSync(new URL(file, import.meta.url), 'utf-8');

describe('chat screens load through the race-safe helpers', () => {
  it('the chat page opens a chat with loadChatForScreen, so a slow response cannot show under another chat', () => {
    const chatPage = source('./ChatPage.tsx');
    expect(chatPage).toContain("import { loadChatForScreen } from './chatLoading';");
    expect(chatPage).toMatch(/loadChatForScreen\(chatId, apiGetMessages, \(id\) => conversationIdRef\.current === id\)/);
  });

  it('the sidebar refreshes chats with createChatListLoader and never empties the list on a failed refresh', () => {
    const layout = source('../layouts/AppLayout.tsx');
    expect(layout).toContain("import { CHAT_LIST_CHANGED, createChatListLoader } from './chatListLoader';");
    expect(layout).toContain('createChatListLoader(() => apiGetChats()');
    expect(layout).not.toContain('setChats([])');
  });
});
