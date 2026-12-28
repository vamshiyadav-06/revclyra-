/**
 * The documents of the chat on screen and which one the preview panel shows.
 *
 * - Opening a chat lists its documents (the server also restores documents of older answers); nothing opens.
 * - A new answer that links files triggers a refresh; while a preview is being prepared (or a linked file is
 *   not listed yet) the list is polled.
 * - When a preview this page watched being prepared becomes ready, or a new document arrives ready, the panel
 *   opens it automatically, once per document. The chat stays usable throughout.
 *
 * Framework-free (the React hook in useChatDocuments.ts subscribes to it), so it is tested with fake timers.
 */
import type { GeneratedDocument } from '../../types';
import { isPreviewInProgress, isPreviewReady } from './previewModel';

export interface ChatDocumentsApi {
  list: (chatId: string) => Promise<GeneratedDocument[]>;
  retry: (fileId: string) => Promise<GeneratedDocument>;
}

export interface ChatDocumentsState {
  chatId: string | null;
  documents: GeneratedDocument[];
  /** The first list of this chat has arrived. */
  loaded: boolean;
  /** The document the preview panel shows; null = panel closed. */
  openId: string | null;
  error: string | null;
}

export interface ChatDocumentsOptions {
  pollMs?: number;
  /** Polls per chat before giving up on a preview that never finishes (default about 10 minutes). */
  maxPolls?: number;
  /** Polls spent waiting for a linked file to be listed (an answer saved a moment ago). */
  maxMissingPolls?: number;
  setTimer?: (fn: () => void, ms: number) => unknown;
  clearTimer?: (handle: unknown) => void;
}

const EMPTY: ChatDocumentsState = { chatId: null, documents: [], loaded: false, openId: null, error: null };

export class ChatDocumentsStore {
  private state: ChatDocumentsState = EMPTY;
  private listeners = new Set<() => void>();
  private generation = 0;
  private timer: unknown = null;
  private polls = 0;
  private missingPolls = 0;
  private linkedIds: string[] = [];
  private initialIds: Set<string> | null = null;
  private seenInProgress = new Set<string>();
  private autoOpened = new Set<string>();
  private inFlight = false;
  private refreshAgain = false;
  private readonly api: ChatDocumentsApi;
  private readonly pollMs: number;
  private readonly maxPolls: number;
  private readonly maxMissingPolls: number;
  private readonly setTimer: (fn: () => void, ms: number) => unknown;
  private readonly clearTimer: (handle: unknown) => void;

  constructor(api: ChatDocumentsApi, options: ChatDocumentsOptions = {}) {
    this.api = api;
    this.pollMs = options.pollMs ?? 2500;
    this.maxPolls = options.maxPolls ?? 240;
    this.maxMissingPolls = options.maxMissingPolls ?? 6;
    this.setTimer = options.setTimer ?? ((fn, ms) => setTimeout(fn, ms));
    this.clearTimer = options.clearTimer ?? ((handle) => clearTimeout(handle as ReturnType<typeof setTimeout>));
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getState = (): ChatDocumentsState => this.state;

  private set(patch: Partial<ChatDocumentsState>) {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((listener) => listener());
  }

  /** The chat on screen changed: forget the previous chat's documents and panel, list the new chat's. */
  setChat(chatId: string | null): void {
    if (chatId === this.state.chatId) return;
    this.generation += 1;
    this.stopTimer();
    this.polls = 0;
    this.missingPolls = 0;
    this.linkedIds = [];
    this.initialIds = null;
    this.seenInProgress = new Set();
    this.autoOpened = new Set();
    this.inFlight = false;
    this.refreshAgain = false;
    this.set({ ...EMPTY, chatId });
    if (chatId) void this.refresh();
  }

  /** Files linked in the chat's answers; a file not listed yet means a new answer created it. */
  setLinkedIds(ids: string[]): void {
    const known = new Set(this.state.documents.map((doc) => doc.id));
    const added = ids.filter((id) => !this.linkedIds.includes(id));
    this.linkedIds = ids;
    if (this.state.chatId && this.state.loaded && added.some((id) => !known.has(id))) {
      this.missingPolls = 0;
      this.polls = 0;
      void this.refresh();
    }
  }

  open(fileId: string): void {
    if (this.state.documents.some((doc) => doc.id === fileId)) this.set({ openId: fileId });
  }

  close(): void {
    this.set({ openId: null });
  }

  async retry(fileId: string): Promise<void> {
    const generation = this.generation;
    const updated = await this.api.retry(fileId);
    if (generation !== this.generation) return;
    this.seenInProgress.add(fileId);
    this.autoOpened.delete(fileId);
    this.set({ documents: this.state.documents.map((doc) => (doc.id === fileId ? updated : doc)) });
    this.polls = 0;
    this.schedule();
  }

  dispose(): void {
    this.generation += 1;
    this.stopTimer();
    this.listeners.clear();
  }

  /** Fetch the chat's documents now (a refresh already running is followed by one more). */
  async refresh(): Promise<void> {
    const chatId = this.state.chatId;
    if (!chatId) return;
    if (this.inFlight) {
      this.refreshAgain = true;
      return;
    }
    this.inFlight = true;
    const generation = this.generation;
    this.stopTimer();
    try {
      const documents = await this.api.list(chatId);
      if (generation !== this.generation) return;
      this.apply(documents);
    } catch (err) {
      if (generation !== this.generation) return;
      this.set({ loaded: true, error: err instanceof Error ? err.message : 'Could not load the documents of this chat.' });
    } finally {
      if (generation === this.generation) {
        this.inFlight = false;
        if (this.refreshAgain) {
          this.refreshAgain = false;
          void this.refresh();
        } else {
          this.schedule();
        }
      }
    }
  }

  private apply(documents: GeneratedDocument[]) {
    const firstList = this.initialIds === null;
    if (firstList) this.initialIds = new Set(documents.map((doc) => doc.id));
    let autoOpen: string | null = null;
    for (const doc of documents) {
      if (isPreviewInProgress(doc)) {
        this.seenInProgress.add(doc.id);
      } else if (isPreviewReady(doc) && !this.autoOpened.has(doc.id)) {
        const watched = this.seenInProgress.has(doc.id) || !this.initialIds!.has(doc.id);
        if (watched) {
          this.autoOpened.add(doc.id);
          autoOpen = doc.id; // the newest one wins when several finish together
        }
      }
    }
    const openId = this.state.openId && documents.some((doc) => doc.id === this.state.openId) ? this.state.openId : null;
    this.set({ documents, loaded: true, error: null, openId: autoOpen ?? openId });
  }

  private needsPolling(): boolean {
    if (this.state.documents.some(isPreviewInProgress)) return this.polls < this.maxPolls;
    const listed = new Set(this.state.documents.map((doc) => doc.id));
    const missing = this.linkedIds.some((id) => !listed.has(id));
    return missing && this.missingPolls < this.maxMissingPolls;
  }

  private schedule() {
    this.stopTimer();
    if (!this.state.chatId || !this.needsPolling()) return;
    const generation = this.generation;
    this.timer = this.setTimer(() => {
      this.timer = null;
      if (generation !== this.generation) return;
      this.polls += 1;
      if (!this.state.documents.some(isPreviewInProgress)) this.missingPolls += 1;
      void this.refresh();
    }, this.pollMs);
  }

  private stopTimer() {
    if (this.timer !== null) {
      this.clearTimer(this.timer);
      this.timer = null;
    }
  }
}
