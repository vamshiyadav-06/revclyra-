import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

// The repo has no DOM test library, so the race guarantees live in the pure helpers (chatLoading.test.ts,
// chatListLoader.test.ts). These checks make sure the screens keep using them (audit FE-21, FE-22).
const source = (file: string) => readFileSync(new URL(file, import.meta.url), 'utf-8');

describe('chat screens load through the race-safe helpers', () => {
  it('routes RFP creation requests to Document Discovery even when attachments are present', () => {
    const chatPage = source('./ChatPage.tsx');
    expect(chatPage).toContain("import { isRfpCreationRequest, needsRfpIntentCheck } from '../components/chat/documentDiscovery';");
    expect(chatPage).toMatch(/let opensRfpQuestionnaire = !forceNormalChat && isRfpCreationRequest\(content\);/);
    expect(chatPage).toMatch(/!opensRfpQuestionnaire && needsRfpIntentCheck\(content\)\) \{\s*\/\/[^\n]*\n\s*setIsLoading\(true\);\s*opensRfpQuestionnaire = await apiCheckRfpIntent\(content\);/);
    expect(chatPage).toMatch(/if \(opensRfpQuestionnaire\) \{/);
    expect(chatPage).toMatch(/apiStartDocumentDiscovery\(targetChatId, content, attachments\)/);
    expect(chatPage).not.toMatch(/isRfpCreationRequest\(content\).*attachments/);
  });

  it('the chat page opens a chat with loadChatForScreen, so a slow response cannot show under another chat', () => {
    const chatPage = source('./ChatPage.tsx');
    expect(chatPage).toContain("import { loadChatForScreen } from './chatLoading';");
    expect(chatPage).toMatch(/loadChatForScreen\(chatId, apiGetMessages, \(id\) => conversationIdRef\.current === id\)/);
  });

  it('Stop cancels the answer on the server through createStreamStopper, even before the stream id arrives', () => {
    // Before 2026-12-10 Stop only cancelled server-side when the stream id was already known; a Stop pressed
    // earlier aborted the browser request while the server kept generating, saving and charging the answer.
    const chatPage = source('./ChatPage.tsx');
    expect(chatPage).toContain("import { createStreamStopper, type StreamStopper } from './streamStop';");
    expect(chatPage).toMatch(/const stopper = createStreamStopper\(\{/);
    expect(chatPage).toContain('stopper.setStreamId(streamId);');
    expect(chatPage).toContain('if (!stopper.beginSend()) return;');
    expect(chatPage).toContain('stopper.requestStop(stoppedContent);');
    expect(chatPage).not.toMatch(/stoppedContent\.trim\(\) && streamIdRef\.current/);
  });

  it('the sidebar refreshes chats with createChatListLoader and never empties the list on a failed refresh', () => {
    const layout = source('../layouts/AppLayout.tsx');
    expect(layout).toContain("import { CHAT_LIST_CHANGED, createChatListLoader } from './chatListLoader';");
    expect(layout).toContain('createChatListLoader(() => apiGetChats()');
    expect(layout).not.toContain('setChats([])');
  });
});

describe('route code splitting', () => {
  it('App loads every page lazily, so the main bundle carries no page code (it was 509 kB with static imports)', () => {
    const app = source('../App.tsx');
    expect(app).not.toMatch(/^import .* from '\.\/(?:pages|layouts\/AppLayout)/m);
    expect(app).toContain("const AdminArea = lazy(() => import('./pages/admin/AdminLayout')");
    expect(app).toContain("const ChatPage = lazy(() => import('./pages/ChatPage')");
    expect(app).toContain('<Suspense fallback={<RouteLoading />}>');
  });

  it('the layouts keep their sidebar and header on screen while a lazy page downloads', () => {
    expect(source('../layouts/AppLayout.tsx')).toMatch(/<Suspense fallback=\{null\}>\s*<Outlet \/>/);
    expect(source('./admin/AdminLayout.tsx')).toMatch(/<Suspense fallback=\{null\}>\s*<Outlet \/>/);
  });
});

describe('knowledge-base admin live refresh', () => {
  it('progress events reload the tab the admin has open now, not the tab open when the stream connected', () => {
    const page = source('./DocumentManagementPage.tsx');
    // The stream subscribes once; its callbacks must read the current tab and search through an effect event.
    expect(page).toMatch(/const refreshListed = useEffectEvent\(\(\) => \{\s*fetchDocuments\(activeTab, searchQuery, true\);/);
    const stream = page.slice(page.indexOf('const unsubscribeStream = connectProcessingStream('),
      page.indexOf('unsubscribeStream();'));
    expect(stream).toContain('refreshListed();');
    expect(stream).not.toContain('fetchDocuments(');
  });
});
