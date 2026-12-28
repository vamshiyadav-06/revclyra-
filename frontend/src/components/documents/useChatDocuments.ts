import { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import type { GeneratedDocument, Message } from '../../types';
import { apiListChatDocuments, apiRetryDocumentPreview } from '../../services/api';
import { ChatDocumentsStore, type ChatDocumentsState } from './chatDocuments';
import { linkedDocumentIds } from './previewModel';

export interface ChatDocuments extends ChatDocumentsState {
  open: (fileId: string) => void;
  close: () => void;
  retry: (fileId: string) => Promise<void>;
  byId: Record<string, GeneratedDocument>;
}

/** The documents of the chat on screen (see chatDocuments.ts); `messages` reveal newly created files. */
export function useChatDocuments(chatId: string | null | undefined, messages: Message[]): ChatDocuments {
  const [store] = useState(() => new ChatDocumentsStore({ list: apiListChatDocuments, retry: apiRetryDocumentPreview }));
  const state = useSyncExternalStore(store.subscribe, store.getState, store.getState);

  useEffect(() => {
    store.setChat(chatId ?? null);
    // Leaving the chat (or the page) stops polling; StrictMode's remount simply lists again.
    return () => store.setChat(null);
  }, [store, chatId]);

  const linkedKey = linkedDocumentIds(messages).join(',');
  useEffect(() => {
    store.setLinkedIds(linkedKey ? linkedKey.split(',') : []);
  }, [store, linkedKey, state.loaded]);

  return useMemo(() => ({
    ...state,
    byId: Object.fromEntries(state.documents.map((doc) => [doc.id, doc])),
    open: (fileId: string) => store.open(fileId),
    close: () => store.close(),
    retry: (fileId: string) => store.retry(fileId),
  }), [state, store]);
}
