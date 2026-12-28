import type { User, Chat, ChatMode, Message, MessageFeedback,Citation, WebSource, WebImage, DocumentAttachment, DocumentListResponse, GeneratedDocument, ProcessingProgress, TokenSavingsSummary, TokenUsage } from '../types';
import type {
  ActivationCodeDetails,
  AdminOrganisation,
  AdminOrganisationDetail,
  AdminOrganisationIssued,
  AuthTokenResponse,
  IndividualUser,
  IndividualUsersResponse,
  IssuedActivationCode,
  KnowledgeCategory,
  KnowledgeListResponse,
  OrganisationStatus,
  OrgActivity,
  OrgMe,
  OrgMember,
  OrgMemberCreated,
  OrgRequestPayload,
  OrgRole,
  OrgSummary,
  SharedAnswerComment,
  SharedAnswerDetail,
} from '../types';
import { API_BASE_URL } from './apiBase';
import { coalesceSameTurn } from './coalesce';

export const TOKEN_STORAGE_KEY = 'sap_assistant_token';
const REFRESH_REQUEST_HEADER = 'X-Refresh-Request';

export const getStoredToken = (): string | null => {
  return localStorage.getItem(TOKEN_STORAGE_KEY);
};

export const setStoredToken = (token: string): void => {
  localStorage.setItem(TOKEN_STORAGE_KEY, token);
};

export const clearStoredToken = (): void => {
  localStorage.removeItem(TOKEN_STORAGE_KEY);
};

const authHeaders = (): Record<string, string> => {
  const token = getStoredToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
};

const SERVER_UNREACHABLE = 'Cannot reach the server. Check your connection and make sure the backend is running.';
const SERVER_TIMEOUT = 'The server stopped responding. Please try again.';
const SESSION_EXPIRED = 'Your session has expired. Please sign in again.';
/** The single message the backend returns for every activation failure. */
export const ACTIVATION_CODE_INVALID = 'This activation code is not valid. Ask your Clyptus administrator for a new code.';
const CREATE_CHAT_TIMEOUT_MS = 15_000;

/** A failed request, with the HTTP status when the server answered. */
export class ApiError extends Error {
  status?: number;
  /** The parsed JSON error body, when the server sent one (for example `{detail, id}` on a 409). */
  body?: Record<string, unknown>;
  constructor(message: string, status?: number, body?: Record<string, unknown>) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.body = body;
  }
}

const httpError = (resp: Response, action: string): ApiError =>
  new ApiError(
    resp.status === 401
      ? SESSION_EXPIRED
      : resp.status === 402
        ? 'You have used all your tokens.'
        : resp.status === 429
          ? 'You already have answers in progress. Wait for one to finish, then try again.'
          : resp.status === 503
            ? 'The assistant is busy right now. Please try again in a few seconds.'
            : `${action} (HTTP ${resp.status}).`,
    resp.status,
  );

// A 401 on a request that carried our token means the session ended (expired, revoked or logged out
// elsewhere). One handler, registered by AuthContext, clears state and returns the user to sign-in.
let unauthorizedHandler: (() => void) | null = null;
export const setUnauthorizedHandler = (handler: (() => void) | null): void => {
  unauthorizedHandler = handler;
};

const carriesToken = (init?: RequestInit): boolean => {
  const headers = init?.headers;
  if (!headers) return false;
  if (headers instanceof Headers) return headers.has('Authorization');
  if (Array.isArray(headers)) return headers.some(([name]) => name.toLowerCase() === 'authorization');
  return Object.keys(headers).some((name) => name.toLowerCase() === 'authorization');
};

const reportIfUnauthorized = (resp: Response, init?: RequestInit): void => {
  if (resp.status === 401 && carriesToken(init)) unauthorizedHandler?.();
};

let refreshInFlight: Promise<string | null> | null = null;

/** Rotate the HttpOnly refresh cookie. Null means the backend definitively rejected the session. */
const refreshAccessToken = (): Promise<string | null> => {
  if (refreshInFlight) return refreshInFlight;
  refreshInFlight = (async () => {
    const response = await fetch(`${API_BASE_URL}/auth/refresh`, {
      method: 'POST',
      headers: { [REFRESH_REQUEST_HEADER]: '1' },
      credentials: 'include',
    });
    if (response.status === 401 || response.status === 403) return null;
    if (!response.ok) throw httpError(response, 'Could not refresh the session');
    const session = (await response.json()) as AuthTokenResponse;
    if (!session.access_token) throw new ApiError('The server returned an invalid session response.');
    setStoredToken(session.access_token);
    return session.access_token;
  })().finally(() => {
    refreshInFlight = null;
  });
  return refreshInFlight;
};

const withBearer = (init: RequestInit | undefined, token: string): RequestInit => {
  const headers = new Headers(init?.headers);
  headers.set('Authorization', `Bearer ${token}`);
  return { ...init, headers, credentials: init?.credentials ?? 'same-origin' };
};

/** Retry one expired access token after a CSRF-protected refresh; refresh errors never sign the user out. */
const authenticatedFetch = async (input: string, init?: RequestInit): Promise<Response> => {
  const first = await fetch(input, init);
  if (first.status !== 401 || !carriesToken(init)) return first;

  const token = await refreshAccessToken();
  if (!token) {
    return first;
  }
  const retry = await fetch(input, withBearer(init, token));
  return retry;
};

/** fetch for authenticated API calls: refreshes once before reporting a rejected session. */
const authFetch = async (input: string, init?: RequestInit): Promise<Response> => {
  const resp = await authenticatedFetch(input, init);
  reportIfUnauthorized(resp, init);
  return resp;
};

export const apiLogout = async (): Promise<void> => {
  await authFetch(`${API_BASE_URL}/auth/logout`, {
    method: 'POST',
    headers: { ...authHeaders(), [REFRESH_REQUEST_HEADER]: '1' },
  });
};

// fetch() rejects with a bare "Failed to fetch" when the backend is down; surface the real cause.
// A caller's own abort (Stop button) is passed through unchanged so it can be told apart.
const fetchBackend = async (url: string, init?: RequestInit): Promise<Response> => {
  try {
    const resp = await authenticatedFetch(url, init);
    reportIfUnauthorized(resp, init);
    return resp;
  } catch (err) {
    if (init?.signal?.aborted) {
      if ((init.signal.reason as Error | undefined)?.name === 'TimeoutError') throw new ApiError(SERVER_TIMEOUT);
      throw err;
    }
    throw new ApiError(SERVER_UNREACHABLE);
  }
};

// Auth API
export const apiDeleteMyAccount = async (currentPassword: string): Promise<void> => {
  const resp = await fetchBackend(`${API_BASE_URL}/auth/me`, {
    method: 'DELETE',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ current_password: currentPassword }),
  });
  if (resp.status !== 204) {
    const body = await resp.json().catch(() => ({}));
    if (typeof body?.detail === 'string') throw new ApiError(body.detail, resp.status);
    throw httpError(resp, 'Could not delete your account');
  }
  // Finish any rotation already in flight before the caller clears local authentication.
  await refreshInFlight?.catch(() => undefined);
};

/** POST /auth/register: creates the account and returns it; it does not start a session. */
export const apiRegister = async (name: string, email: string, password: string): Promise<User> => {
  const resp = await fetchBackend(`${API_BASE_URL}/auth/register`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, email, password }),
  });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(errorData.detail || 'Registration failed');
  }
  return resp.json();
};

export const apiLogin = async (email: string, password: string, unlockKey?: string, mfaCode?: string) => {
  const resp = await fetchBackend(`${API_BASE_URL}/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password, ...(unlockKey ? { unlock_key: unlockKey } : {}), ...(mfaCode ? { mfa_code: mfaCode } : {}) }),
  });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new ApiError(errorData.detail || 'Invalid email or password', resp.status);
  }
  return resp.json();
};

export const apiGetRegistrationStatus = async (): Promise<{ registration_enabled: boolean }> => {
  const resp = await fetchBackend(`${API_BASE_URL}/auth/registration-status`);
  if (!resp.ok) throw new ApiError('Could not load sign-up availability.', resp.status);
  return resp.json();
};

export const apiAdminLogin = async (email: string, password: string, unlockKey?: string, mfaCode?: string) => {
  const resp = await fetchBackend(`${API_BASE_URL}/auth/admin-login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password, ...(unlockKey ? { unlock_key: unlockKey } : {}), ...(mfaCode ? { mfa_code: mfaCode } : {}) }),
  });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new ApiError(errorData.detail || 'Invalid administrator email or password', resp.status);
  }
  return resp.json();
};


export const apiGetMe = async (): Promise<User> => {
  const resp = await authFetch(`${API_BASE_URL}/auth/me`, {
    headers: { ...authHeaders() },
  });
  if (!resp.ok) {
    throw new ApiError('Unauthorized', resp.status);
  }
  return resp.json();
};

// Chats API
export const apiGetChats = async (search?: string, projectId?: string): Promise<Chat[]> => {
  // A plain string, not `new URL(...)`: the default API base "/api" is relative to the page.
  const url = `${API_BASE_URL}${withQuery('/chats', { search, project_id: projectId })}`;

  const resp = await authFetch(url, {
    headers: { ...authHeaders() },
  });
  if (!resp.ok) throw new Error('Failed to load chats');
  return resp.json();
};

/** Starts a chat; with `projectId` the chat is saved in that project (one of the user's own). */
export const apiCreateChat = async (title?: string, projectId?: string): Promise<Chat> => {
  const resp = await fetchBackend(`${API_BASE_URL}/chats`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify(projectId ? { title: title || 'New SAP Chat', project_id: projectId } : { title: title || 'New SAP Chat' }),
    signal: AbortSignal.timeout(CREATE_CHAT_TIMEOUT_MS),
  });
  if (!resp.ok) throw httpError(resp, 'Could not start a new chat');
  return resp.json();
};

// ==========================================
// Projects (folders for related chats, stored on the server)
// ==========================================

export interface ServerProject {
  id: string;
  name: string;
  description: string | null;
  is_pinned: boolean;
  created_at: string;
  updated_at: string;
  chat_count: number;
}

const projectRequest = async <T>(path: string, action: string, init?: RequestInit): Promise<T> => {
  const resp = await authFetch(`${API_BASE_URL}/projects${path}`, {
    ...init,
    headers: { ...(init?.body ? { 'Content-Type': 'application/json' } : {}), ...authHeaders() },
  });
  if (!resp.ok) throw httpError(resp, action);
  return (resp.status === 204 ? undefined : await resp.json()) as T;
};

export const apiGetProjects = (): Promise<ServerProject[]> => projectRequest('', 'Could not load projects');

export const apiCreateProject = (project: { name: string; description?: string; is_pinned?: boolean }): Promise<ServerProject> =>
  projectRequest('', 'Could not create the project', { method: 'POST', body: JSON.stringify(project) });

export const apiUpdateProject = (
  id: string,
  changes: { name?: string; description?: string; is_pinned?: boolean },
): Promise<ServerProject> =>
  projectRequest(`/${encodeURIComponent(id)}`, 'Could not update the project', {
    method: 'PATCH',
    body: JSON.stringify(changes),
  });

/** Deletes the project only; its chats stay in the chat list. */
export const apiDeleteProject = (id: string): Promise<void> =>
  projectRequest(`/${encodeURIComponent(id)}`, 'Could not delete the project', { method: 'DELETE' });

export const apiUpdateChat = async (chatId: string, title: string): Promise<Chat> => {
  const resp = await authFetch(`${API_BASE_URL}/chats/${chatId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ title }),
  });
  if (!resp.ok) throw new Error('Failed to update chat');
  return resp.json();
};

export const apiDeleteChat = async (chatId: string): Promise<void> => {
  const resp = await authFetch(`${API_BASE_URL}/chats/${chatId}`, {
    method: 'DELETE',
    headers: { ...authHeaders() },
  });
  if (!resp.ok) throw new Error('Failed to delete chat');
};

export const apiSetQuestionLanguage = async (language: string | null): Promise<User> => {
  const resp = await authFetch(`${API_BASE_URL}/auth/me/question-language`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ language }),
  });
  if (!resp.ok) throw new Error('Failed to change the question language');
  return resp.json();
};

export const apiSetLanguage = async (language: string): Promise<User> => {
  const resp = await authFetch(`${API_BASE_URL}/auth/me/language`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ language }),
  });
  if (!resp.ok) throw new Error('Failed to change the language');
  return resp.json();
};

/** A thing the user asked the assistant to remember ("save it"). */
export interface SavedMemory {
  id: string;
  content: string;
  created_at: string | null;
}

export const apiListMemories = async (): Promise<SavedMemory[]> => {
  const resp = await authFetch(`${API_BASE_URL}/memories`, { headers: { ...authHeaders() } });
  if (!resp.ok) throw new Error('Failed to load saved memory');
  return resp.json();
};

export const apiDeleteMemory = async (id: string): Promise<void> => {
  const resp = await authFetch(`${API_BASE_URL}/memories/${encodeURIComponent(id)}`, {
    method: 'DELETE',
    headers: { ...authHeaders() },
  });
  if (!resp.ok) throw new Error('Failed to delete saved memory');
};

export const apiDeleteAllMemories = async (): Promise<void> => {
  const resp = await authFetch(`${API_BASE_URL}/memories`, { method: 'DELETE', headers: { ...authHeaders() } });
  if (!resp.ok) throw new Error('Failed to delete saved memory');
};

// Messages API
export interface DiscoveryQuestion {
  id: string;
  requirement_key: string;
  category: string;
  title?: string;
  description?: string;
  text: string;
  input_type: string;
  required: boolean;
  allow_custom: boolean;
  options?: string[];
  recommended_option?: string | null;
  recommendation_explanation?: string | null;
  resolves_conflict?: boolean;
}

export interface DiscoveryFinding {
  requirement_key: string;
  explanation?: string;
  description?: string;
  values?: string[];
}

export interface DiscoverySession {
  id: string;
  chat_id: string;
  message_id?: string | null;
  answer_message_id?: string | null;
  answer_message_content?: string | null;
  document_type: string;
  initial_request?: string;
  status: string;
  requirements: Record<string, { value: unknown; source: string; confirmation: string; confidence: number; evidence?: string; clarification_status?: string; validation_issue?: string }>;
  assumptions: string[];
  ambiguities: DiscoveryFinding[];
  conflicts: DiscoveryFinding[];
  questions: DiscoveryQuestion[];
  active_question_batch_id?: string | null;
  completed_question_batch_ids?: string[];
  answers: Record<string, unknown>;
  unresolved_critical: string[];
  version: number;
  approved_at?: string | null;
  generation_status?: string | null;
  generation_progress?: { stage?: string; completed?: number; total?: number; active_section_id?: string; message?: string } | null;
  generation_sections: Array<{ id: string; title: string; status: string; technical: boolean; requirement_ids: string[] }>;
  traceability_matrix: Array<{ requirement_id: string; approved_requirement: string; document_section: string; coverage_status: string;
    section_id?: string; relevant_content?: string; remaining_gap?: string }>;
  quality_report?: Record<string, any> | null;
  generated_message_id?: string | null;
}

export const apiStartDocumentDiscovery = async (
  chatId: string,
  initialRequest: string,
  attachments?: DocumentAttachment[],
): Promise<DiscoverySession> => {
  const resp = await authFetch(`${API_BASE_URL}/document-discovery`, {
    method: 'POST', headers: { ...authHeaders(), 'Content-Type': 'application/json' },
    body: JSON.stringify({
      chat_id: chatId,
      initial_request: initialRequest,
      attachments: attachments && attachments.length > 0 ? attachments : undefined,
    }),
  });
  if (resp.status === 404) throw new ApiError('The RFP questionnaire is unavailable on this server. Ask your administrator to check that it is enabled.', 404);
  if (resp.status === 503) throw new ApiError('The RFP questionnaire is temporarily unavailable. Send your request again to retry.', 503);
  if (!resp.ok) throw httpError(resp, 'Could not open the RFP questionnaire');
  return resp.json();
};

/** Whether a message the chat page's rules could not decide asks for a new RFP (the API's intent classifier).
 * Any failure answers "no": the message is then answered in the chat. */
export const apiCheckRfpIntent = async (text: string): Promise<boolean> => {
  try {
    const resp = await authFetch(`${API_BASE_URL}/document-discovery/intent`, {
      method: 'POST', headers: { ...authHeaders(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    });
    if (!resp.ok) return false;
    const result = await resp.json();
    return result?.start_rfp === true;
  } catch {
    return false;
  }
};

export const apiGetActiveDocumentDiscovery = async (chatId: string): Promise<DiscoverySession | null> => {
  const resp = await authFetch(`${API_BASE_URL}/document-discovery/chat/${chatId}/active`, { headers: { ...authHeaders() } });
  if (!resp.ok) throw new Error('Could not restore the RFP questionnaire');
  return resp.json();
};

export const apiGetDocumentDiscovery = async (sessionId: string): Promise<DiscoverySession> => {
  const resp = await authFetch(`${API_BASE_URL}/document-discovery/${sessionId}`, { headers: { ...authHeaders() } });
  if (!resp.ok) throw new Error('Could not refresh RFP generation status');
  return resp.json();
};

export const apiGetInternalRfpVerification = async (sessionId: string): Promise<unknown> => {
  const resp = await authFetch(`${API_BASE_URL}/document-discovery/${encodeURIComponent(sessionId)}/verification`, { headers: { ...authHeaders() } });
  if (!resp.ok) throw new Error('Could not load the internal verification report');
  return resp.json();
};

export const apiSubmitDocumentDiscoveryAnswers = async (session: DiscoverySession, answers: Record<string, unknown>): Promise<DiscoverySession> => {
  const resp = await authFetch(`${API_BASE_URL}/document-discovery/${session.id}/answers`, {
    method: 'POST', headers: { ...authHeaders(), 'Content-Type': 'application/json' },
    body: JSON.stringify({ version: session.version, answers }),
  });
  if (!resp.ok) throw new Error(resp.status === 409 ? 'The questionnaire changed. Reload it and try again.' : 'Could not save questionnaire answers');
  return resp.json();
};

export const apiApproveDocumentDiscovery = async (session: DiscoverySession): Promise<DiscoverySession> => {
  const resp = await authFetch(`${API_BASE_URL}/document-discovery/${session.id}/approve?version=${session.version}`, {
    method: 'POST', headers: { ...authHeaders() },
  });
  if (!resp.ok) throw new Error('Resolve critical requirements before approving');
  return resp.json();
};

export const apiReviseDocumentDiscovery = async (session: DiscoverySession): Promise<DiscoverySession> => {
  const resp = await authFetch(`${API_BASE_URL}/document-discovery/${session.id}/revise`, {
    method: 'POST', headers: { ...authHeaders() },
  });
  if (!resp.ok) throw new Error('Could not start a new requirements revision');
  return resp.json();
};

export const apiCancelDocumentDiscovery = async (session: DiscoverySession): Promise<DiscoverySession> => {
  const resp = await authFetch(`${API_BASE_URL}/document-discovery/${session.id}/cancel`, {
    method: 'POST', headers: { ...authHeaders() },
  });
  if (!resp.ok) throw new Error('Could not close discovery');
  return resp.json();
};

export const apiStreamRfpGeneration = (session: DiscoverySession, callbacks: StreamCallbacks, signal?: AbortSignal): Promise<void> =>
  streamSSE(`${API_BASE_URL}/document-discovery/${session.id}/generate`, { version: session.version }, callbacks, signal);

export const apiStreamRfpSectionRegeneration = (session: DiscoverySession, sectionId: string, callbacks: StreamCallbacks, signal?: AbortSignal): Promise<void> =>
  streamSSE(`${API_BASE_URL}/document-discovery/${session.id}/generate/sections/${encodeURIComponent(sectionId)}`,
    { version: session.version }, callbacks, signal);

/** GET /auth/me/token-savings: estimated tokens saved across the user's answers. */
export const apiGetTokenSavings = async (): Promise<TokenSavingsSummary> => {
  const resp = await authFetch(`${API_BASE_URL}/auth/me/token-savings`, { headers: { ...authHeaders() } });
  if (!resp.ok) throw new Error('Failed to load token savings');
  return resp.json();
};

export const apiGetMessages = async (chatId: string): Promise<Message[]> => {
  const resp = await authFetch(`${API_BASE_URL}/chats/${chatId}/messages`, {
    headers: { ...authHeaders() },
  });
  if (!resp.ok) throw new Error('Failed to load messages');
  return resp.json();
};

export const apiExtractDocument = async (file: File): Promise<{
  filename: string;
  file_type: string;
  size_bytes: number;
  page_count: number;
  char_count: number;
  preview: string;
  text: string;
  detected_question?: string | null;
  analysis_method?: 'vision' | 'vision+ocr' | 'ocr' | null;
}> => {
  const formData = new FormData();
  formData.append('file', file);
  const headers = authHeaders();
  // Ensure browser sets multipart/form-data boundary automatically
  delete (headers as Record<string, string>)['Content-Type'];

  const resp = await authFetch(`${API_BASE_URL}/chats/extract-document`, {
    method: 'POST',
    headers,
    body: formData,
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    throw new Error(err.detail || `Failed to extract document (${resp.statusText})`);
  }
  return resp.json();
};

/** Downloads a document the assistant created for this user (fetched with the login, then saved by the browser). */
export const apiDownloadGeneratedFile = async (fileId: string, filename: string): Promise<void> => {
  const resp = await authFetch(`${API_BASE_URL}/files/${fileId}`, { headers: { ...authHeaders() } });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    throw new Error(typeof err.detail === 'string' ? err.detail : 'The file could not be downloaded.');
  }
  saveBlob(await resp.blob(), filename);
};

const saveBlob = (blob: Blob, filename: string): void => {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
};

const documentError = async (resp: Response, fallback: string): Promise<ApiError> => {
  const err = await resp.json().catch(() => ({}));
  const detail = err?.detail;
  const message = typeof detail === 'string' ? detail : typeof detail?.message === 'string' ? detail.message : fallback;
  return new ApiError(message, resp.status, typeof detail === 'object' && detail ? detail : undefined);
};

/** The documents created in a conversation, oldest first, with their preview state. */
export const apiListChatDocuments = async (chatId: string): Promise<GeneratedDocument[]> => {
  const resp = await authFetch(`${API_BASE_URL}/chats/${encodeURIComponent(chatId)}/documents`, { headers: { ...authHeaders() } });
  if (!resp.ok) throw await documentError(resp, 'Could not load the documents of this chat.');
  const body = await resp.json();
  return Array.isArray(body?.documents) ? body.documents : [];
};

/** The PDF preview's bytes (fetched with the user's login; the panel renders them with PDF.js). */
export const apiFetchDocumentPreview = async (fileId: string, signal?: AbortSignal): Promise<ArrayBuffer> => {
  const resp = await authFetch(`${API_BASE_URL}/generated-documents/${fileId}/preview`, { headers: { ...authHeaders() }, signal });
  if (!resp.ok) throw await documentError(resp, 'The preview could not be loaded.');
  return resp.arrayBuffer();
};

/** Saves the PDF preview as a file. */
export const apiDownloadDocumentPreview = async (fileId: string, filename: string): Promise<void> => {
  const resp = await authFetch(`${API_BASE_URL}/generated-documents/${fileId}/preview?download=1`, { headers: { ...authHeaders() } });
  if (!resp.ok) throw await documentError(resp, 'The PDF could not be downloaded.');
  saveBlob(await resp.blob(), filename);
};

/** Queues a failed preview conversion again; returns the document's new state. */
export const apiRetryDocumentPreview = async (fileId: string): Promise<GeneratedDocument> => {
  const resp = await authFetch(`${API_BASE_URL}/generated-documents/${fileId}/preview/retry`, { method: 'POST', headers: { ...authHeaders() } });
  if (!resp.ok) throw await documentError(resp, 'The preview could not be requested again.');
  return resp.json();
};

/** Reads a web page or online file the user linked (the server only opens public http/https addresses). */
export const apiExtractUrl = async (url: string): Promise<{
  filename: string;
  file_type: string;
  size_bytes: number;
  page_count: number;
  char_count: number;
  preview: string;
  text: string;
}> => {
  const resp = await authFetch(`${API_BASE_URL}/chats/extract-url`, {
    method: 'POST',
    headers: { ...authHeaders(), 'Content-Type': 'application/json' },
    body: JSON.stringify({ url }),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    throw new Error(typeof err.detail === 'string' ? err.detail : 'That link could not be read.');
  }
  return resp.json();
};

/** Saves what was shown of a stopped answer; needs the stream id the server sent at stream start. */
export const apiSavePartialMessage = async (chatId: string, content: string, streamId: string): Promise<void> => {
  try {
    await authFetch(`${API_BASE_URL}/chats/${chatId}/messages/save-partial`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeaders() },
      body: JSON.stringify({ content, stream_id: streamId }),
    });
  } catch (err) {
    console.error('Failed to save partial message:', err);
  }
};

/** Saves a thumbs up/down on an answer; null clears it. */
export const apiSetFeedback = async (chatId: string, messageId: string, value: MessageFeedback | null): Promise<void> => {
  const resp = await authFetch(`${API_BASE_URL}/chats/${chatId}/messages/${messageId}/feedback`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ value }),
  });
  if (!resp.ok) throw new Error('Could not save feedback');
};

/** Creates (or refreshes) the public link for one prompt or answer and returns its token. */
export const apiSharePrompt = async (chatId: string, messageId: string): Promise<string> => {
  const resp = await authFetch(`${API_BASE_URL}/chats/${chatId}/messages/${messageId}/share`, {
    method: 'POST',
    headers: authHeaders(),
  });
  if (!resp.ok) throw new Error('Could not create share link');
  return (await resp.json()).token;
};

/** Public: no login needed to read a shared prompt (and its answer, when an answer was shared). */
export const apiGetSharedPrompt = async (
  token: string
): Promise<{ content: string; answer: string | null; created_at: string }> => {
  const resp = await fetch(`${API_BASE_URL}/shared/prompts/${encodeURIComponent(token)}`);
  if (!resp.ok) throw new Error('Shared prompt not found');
  return resp.json();
};

// SSE Streaming
export interface StreamStatus {
  type: 'status';
  stage: 'thinking' | 'retrieval' | 'reranking' | 'grounding' | 'generation' | 'document_analysis' | string;
  message: string;
}

export interface StreamMetadata {
  message_id?: string;
  source_type?: Message['source_type'];
  grounding_score?: number | null;
  citations?: Citation[];
  web_sources?: WebSource[];
  images?: WebImage[];
  is_in_rag_pipeline?: boolean;
  kb_score?: number;
  web_score?: number;
  winning_score?: number;
  source_scores?: Record<string, number>;
  comparison_audit?: Record<string, unknown>;
  verification_status?: Message['verification_status'];
  internal_evidence_confidence?: number;
  selected_evidence_quality?: number;
  external_search_used?: boolean;
  follow_up_questions?: string[];
  full_answer?: string;
  token_usage?: TokenUsage;
  /** The user's free tokens left after this answer. */
  token_balance?: number;
  llm_provider?: string;
  llm_model?: string;
  regeneration_count?: number;
}

export interface StreamCallbacks {
  onStatus?: (status: StreamStatus) => void;
  onMetadata?: (meta: StreamMetadata) => void;
  onToken?: (token: string) => void;
  /** Running token count for this answer: provider-reported tokens, plus an estimate for a reply still streaming,
   *  so it can be corrected (also downwards) when the provider's count arrives. The final figure is done's
   *  token_usage.used. */
  onUsage?: (tokens: number) => void;
  onDone?: (meta: StreamMetadata, fullAnswer?: string) => void;
  onError?: (err: any) => void;
  /** Stored id of the prompt that this stream answers. */
  onUserMessage?: (messageId: string) => void;
  onStreamId?: (streamId: string) => void;
}

export const apiStreamMessage = (
  chatId: string,
  content: string,
  callbacks: StreamCallbacks,
  signal?: AbortSignal,
  attachments?: DocumentAttachment[],
  mode: ChatMode = 'scholar'
): Promise<void> =>
  streamSSE(
    `${API_BASE_URL}/chats/${chatId}/messages?stream=true`,
    { content, attachments: attachments && attachments.length > 0 ? attachments : undefined, mode },
    callbacks,
    signal
  );

/** Replaces a stored prompt, drops every later message, and streams the new answer. */
export const apiEditMessageStream = (
  chatId: string,
  messageId: string,
  content: string,
  callbacks: StreamCallbacks,
  signal?: AbortSignal,
  mode: ChatMode = 'scholar'
): Promise<void> =>
  streamSSE(`${API_BASE_URL}/chats/${chatId}/messages/${messageId}/edit`, { content, mode }, callbacks, signal);

// The backend sends the response headers at once and then an event at every pipeline stage, so this
// much silence means the connection is stuck (e.g. a hung dev server), not that the answer is slow.
const STREAM_CONNECT_TIMEOUT_MS = 30_000;
const STREAM_IDLE_TIMEOUT_MS = 120_000;

/**
 * Posts a question and reads the SSE answer. Always ends in exactly one of onDone or onError,
 * except when the caller aborts (Stop), which ends silently.
 */
export const streamSSE = async (
  url: string,
  body: Record<string, unknown>,
  callbacks: StreamCallbacks,
  signal?: AbortSignal
): Promise<void> => {
  // Aborted by the caller's signal or by the watchdog when the server goes quiet.
  const controller = new AbortController();
  const forwardAbort = () => controller.abort();
  if (signal?.aborted) controller.abort();
  else signal?.addEventListener('abort', forwardAbort);

  let timedOut = false;
  let watchdog: ReturnType<typeof setTimeout> | undefined;
  const expectDataWithin = (ms: number) => {
    clearTimeout(watchdog);
    watchdog = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, ms);
  };

  let isCompleted = false;

  try {
    expectDataWithin(STREAM_CONNECT_TIMEOUT_MS);
    const resp = await fetchBackend(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...authHeaders(),
      },
      body: JSON.stringify(body),
      signal: controller.signal,
    });

    if (!resp.ok) {
      throw httpError(resp, 'The server could not answer this question');
    }

    const reader = resp.body?.getReader();
    if (!reader) throw new Error('ReadableStream not supported');

    const decoder = new TextDecoder();
    let buffer = '';
    let finalReceivedAnswer: string | undefined = undefined;
    let lastDoneMeta: StreamMetadata = {};

    const finishStream = (meta?: StreamMetadata, fullAnswer?: string) => {
      if (!isCompleted) {
        isCompleted = true;
        const effectiveMeta = meta || lastDoneMeta;
        callbacks.onDone?.(effectiveMeta, fullAnswer || finalReceivedAnswer);
      }
    };

    const processBlock = (block: string) => {
      const trimmed = block.trim();
      if (!trimmed) return;

      const lines = trimmed.split('\n');
      for (const line of lines) {
        if (isCompleted) return;
        const trimmedLine = line.trim();
        if (trimmedLine.startsWith('data:')) {
          const rawData = trimmedLine.slice(5).trim();
          if (!rawData) continue;

          try {
            const parsed = JSON.parse(rawData);

            if (parsed.type === 'status') {
              callbacks.onStatus?.(parsed as StreamStatus);
            } else if (parsed.type === 'token') {
              const tokenContent = parsed.content ?? parsed.token ?? '';
              if (tokenContent) {
                callbacks.onToken?.(tokenContent);
              }
            } else if (parsed.type === 'done') {
              lastDoneMeta = parsed;
              const ans = parsed.answer || parsed.full_answer;
              if (ans) {
                finalReceivedAnswer = ans;
              }
              finishStream(parsed, ans);
            } else if (parsed.type === 'error') {
              // The backend ends the stream after an error event; nothing after it is an answer.
              isCompleted = true;
              callbacks.onError?.(new Error(parsed.message || 'Generation error occurred'));
            } else if (parsed.type === 'usage') {
              if (typeof parsed.tokens === 'number') callbacks.onUsage?.(parsed.tokens);
            } else if (parsed.type === 'user_message') {
              callbacks.onUserMessage?.(parsed.message_id);
            } else if (parsed.type === 'stream') {
              callbacks.onStreamId?.(parsed.stream_id);
            } else if (parsed.citations !== undefined || parsed.message_id !== undefined) {
              lastDoneMeta = { ...lastDoneMeta, ...parsed };
              callbacks.onMetadata?.(parsed);
            }
          } catch (e) {
            console.error('SSE JSON parse error:', e, rawData);
          }
        }
      }
    };

    while (true) {
      expectDataWithin(STREAM_IDLE_TIMEOUT_MS);
      const { done, value } = await reader.read();
      if (done) {
        if (buffer.trim()) {
          processBlock(buffer);
          buffer = '';
        }
        break;
      }

      buffer += decoder.decode(value, { stream: true });
      const normalized = buffer.replace(/\r\n/g, '\n');
      const blocks = normalized.split('\n\n');
      buffer = blocks.pop() || '';

      for (const block of blocks) {
        processBlock(block);
      }
    }

    // The backend always ends with a done or error event; closing without one means it was cut off.
    if (!isCompleted) {
      isCompleted = true;
      callbacks.onError?.(new Error('The answer was cut off before it finished. Please try again.'));
    }
  } catch (err: any) {
    if (isCompleted) return;
    isCompleted = true;
    if (timedOut) {
      callbacks.onError?.(new ApiError(SERVER_TIMEOUT));
      return;
    }
    if (signal?.aborted || err?.name === 'AbortError') {
      console.log('Streaming aborted by user.');
      return;
    }
    callbacks.onError?.(err);
  } finally {
    clearTimeout(watchdog);
    signal?.removeEventListener('abort', forwardAbort);
  }
};

// ==========================================
// Document Management & Processing API
// ==========================================

export const apiGetDocuments = async (params?: {
  status?: string;
  search?: string;
  page?: number;
  page_size?: number;
}): Promise<DocumentListResponse> => {
  const url = `${API_BASE_URL}${withQuery('/documents', {
    status: params?.status !== 'all' ? params?.status : undefined,
    search: params?.search,
    page: params?.page || undefined,
    page_size: params?.page_size || undefined,
  })}`;

  const resp = await authFetch(url, {
    headers: { ...authHeaders() },
  });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(errorData.detail || 'Failed to fetch knowledge base documents');
  }
  return resp.json();
};

export const apiGetDocumentDetails = async (documentId: string): Promise<any> => {
  const resp = await authFetch(`${API_BASE_URL}/documents/${documentId}`, {
    headers: { ...authHeaders() },
  });
  if (!resp.ok) {
    throw new Error('Failed to fetch document details');
  }
  return resp.json();
};

export interface UploadBatchResult {
  status: string;
  registered_count: number;
  duplicate_count?: number;
  documents: any[];
  duplicates?: { filename: string; relative_path?: string | null; existing_id: string; existing_filename: string; requeued: boolean }[];
  errors: any[];
}

export interface UploadConfig {
  max_file_bytes: number;
  max_request_bytes: number;
  max_files_per_request: number;
  allowed_extensions: string[];
  worker_mode: string;
}

export const apiGetUploadConfig = async (): Promise<UploadConfig> => {
  const resp = await authFetch(`${API_BASE_URL}/documents/upload-config`, { headers: { ...authHeaders() } });
  if (!resp.ok) throw new Error('Failed to load upload limits');
  return resp.json();
};

/** One upload request. relativePaths[i] is the folder path of files[i] (e.g. "Billing/SOM/guide.pdf"). */
export const apiUploadDocuments = async (files: File[], relativePaths?: string[]): Promise<UploadBatchResult> => {
  const formData = new FormData();
  files.forEach((file, index) => {
    formData.append('files', file);
    if (relativePaths) formData.append('relative_paths', relativePaths[index] || '');
  });

  const resp = await authFetch(`${API_BASE_URL}/documents/upload`, {
    method: 'POST',
    headers: { ...authHeaders() },
    body: formData,
  });

  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(errorData.detail || 'Failed to upload documents');
  }
  return resp.json();
};

export const apiProcessAllDocuments = async (force: boolean = false): Promise<{
  status: string;
  message: string;
}> => {
  const resp = await authFetch(`${API_BASE_URL}/documents/process-all`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ force }),
  });

  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(errorData.detail || 'Failed to trigger batch document processing');
  }
  return resp.json();
};

const queueControl = async (action: 'pause' | 'resume' | 'cancel'): Promise<{ status: string; progress: ProcessingProgress }> => {
  const resp = await authFetch(`${API_BASE_URL}/documents/processing/${action}`, {
    method: 'POST',
    headers: { ...authHeaders() },
  });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(errorData.detail || `Failed to ${action} document processing`);
  }
  return resp.json();
};

export const apiPauseProcessing = () => queueControl('pause');
export const apiResumeProcessing = () => queueControl('resume');
export const apiCancelProcessing = () => queueControl('cancel');

export const apiProcessIndividualDocument = async (
  documentId: string,
  force: boolean = true
): Promise<{ status: string; message: string }> => {
  const resp = await authFetch(`${API_BASE_URL}/documents/${documentId}/process`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ force }),
  });

  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(errorData.detail || 'Failed to process document');
  }
  return resp.json();
};

export const apiGetProcessingStatus = async (): Promise<ProcessingProgress> => {
  const resp = await authFetch(`${API_BASE_URL}/documents/processing-status`, {
    headers: { ...authHeaders() },
  });
  if (!resp.ok) {
    throw new Error('Failed to fetch processing status');
  }
  return resp.json();
};

export const apiDeleteDocument = async (documentId: string): Promise<{
  success: boolean;
  deleted_document_id: string;
  deleted_filename: string;
  deleted_chunks: number;
  file_deleted_from_disk: boolean;
  vector_database_status: string;
}> => {
  const resp = await authFetch(`${API_BASE_URL}/documents/${documentId}`, {
    method: 'DELETE',
    headers: { ...authHeaders() },
  });

  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(errorData.detail || 'Failed to delete document');
  }
  return resp.json();
};

export const connectProcessingStream = (
  onProgress: (progress: ProcessingProgress) => void,
  onError?: (error: any) => void
): (() => void) => {
  const controller = new AbortController();
  void (async () => {
    try {
      const response = await authFetch(`${API_BASE_URL}/documents/processing-stream`, {
        headers: authHeaders(), signal: controller.signal,
      });
      if (!response.ok || !response.body) throw new Error(`Stream request failed (${response.status})`);
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const frames = buffer.split(/\r?\n\r?\n/);
        buffer = frames.pop() || '';
        for (const frame of frames) {
          const data = frame.split(/\r?\n/).filter((line) => line.startsWith('data:'))
            .map((line) => line.slice(5).trim()).join('\n');
          if (data) onProgress(JSON.parse(data));
        }
      }
    } catch (error) {
      if (!controller.signal.aborted) onError?.(error);
    }
  })();
  return () => controller.abort();
};

export interface AnswerModelStep {
  provider: string;
  model: string;
  /** Offered only after every other model failed (LLM_LAST_RESORT_MODELS). */
  last_resort: boolean;
}

/** One loaded (or failed) embedding model as the backend process reports it, not as configured. */
export interface EmbeddingModelStatus {
  role?: string;
  profile?: string;
  model?: string;
  revision?: string | null;
  runtime?: string;
  device?: string;
  precision?: string;
  state: 'not_loaded' | 'loading' | 'ready' | 'failed';
  error?: string | null;
  expected_dimensions?: number;
  loaded_dimensions?: number | null;
  observed_dimensions?: number;
  load_seconds?: number;
  threads?: number | null;
  integrity?: { status: string; mode?: string; reason?: string };
}

export interface EmbeddingSchedulerStatus {
  name: string;
  queue: { interactive: number; bulk: number; active_texts: number };
  counters: Record<string, number>;
  encode_ms: { p50: number | null; p95: number | null; p99: number | null; samples: number };
  queue_wait_ms: Record<string, { p50: number | null; p95: number | null; p99: number | null; samples: number }>;
  last_error: string | null;
}

export interface RuntimeDiagnostics {
  embedding: {
    configured: Record<string, string | boolean>;
    models: EmbeddingModelStatus[];
    required_ready: boolean;
    required_states: Record<string, string>;
    schedulers: Record<string, EmbeddingSchedulerStatus>;
  };
  retrieval: {
    dense_backend: string;
    index_ready: boolean;
    index_coverage: {
      indexed_chunks: number | null;
      base_compatible: number | null;
      profiles: Record<string, { compatible: number; indexed_chunks: number; missing_or_incompatible: number }>;
    };
    degraded_lexical_only_searches: Record<string, number>;
    base_chunk_vectors_used_for_ranking: boolean;
  };
  features: Record<string, { state?: string; anchors?: string; enabled?: boolean; error?: string | null; anchor_error?: string | null }>;
}

export interface SystemConfig {
  /** Base model: chat memory and the 384-d base chunk column (ranking only under the minilm profile). */
  embedding_model: string;
  embedding_dim: number;
  /** The model that embeds queries for dense retrieval; model/dimensions are null for an unknown profile. */
  retrieval_embedding: {
    profile: string;
    model: string | null;
    dimensions: number | null;
    revision?: string | null;
    runtime?: string;
  };
  /** Actual runtime state of this backend process (absent from older backends). */
  runtime?: RuntimeDiagnostics;
  llm_provider: string;
  llm_model: string;
  /** The models a first answer attempt tries, in order. */
  answer_model_chain: AnswerModelStep[];
  similarity_threshold: number;
  internal_evidence_threshold: number;
  grounding_threshold: number;
  admin_api_key_enabled: boolean;
  signed_in_admin: string;
}

/** One LLM provider in the operations snapshot; every figure covers the last 15 minutes. */
export interface ProviderHealth {
  provider: string;
  calls_15m: number;
  failures_15m: number;
  /** Failures divided by calls (0 to 1); null without calls. */
  failure_share_15m: number | null;
  /** 95th percentile time of the successful calls; null without one. */
  p95_ms: number | null;
  /** Error type of the latest failure in the window, such as "rate_limited". */
  last_error: string | null;
  /** Cooling down after failures: the answer chain skips it for now. */
  paused: boolean;
}

/** A check of the operations snapshot that fires (backend/app/observability/operations.py, ALERT_CHECKS). */
export interface OperationsAlert {
  name: string;
  severity: 'critical' | 'warning';
  message: string;
}

/** An unhandled server error: never its message, only where it happened and the request id to find its logs. */
export interface RecentError {
  at: string;
  route: string;
  error: string;
  request_id: string;
}

/** A metric of the latest evaluation run that got worse than in the accepted run (shares 0-1, or counts). */
export interface EvaluationRegression {
  metric: string;
  accepted: number | null;
  latest: number | null;
}

/**
 * The latest weekly answer-quality evaluation run (backend/app/observability/evaluation_results.py): figures only,
 * never question or answer text. Shares are 0-1; null means the run could not measure that figure.
 */
export type OperationsEvaluation =
  | { available: false; error?: 'unreadable' }
  | {
      available: true;
      generated_at: string;
      age_seconds: number;
      label: string | null;
      dataset_rows: number | null;
      reviewed_rows: number | null;
      draft_rows: number | null;
      /** Some evaluated questions are drafts no SAP BRIM expert has validated yet. */
      provisional: boolean;
      unsupported_claim_rate: number | null;
      citation_correctness: number | null;
      recall_at_10: number | null;
      /** official: expert-reviewed page labels; provisional: agent-checked labels stand in. */
      recall_basis: 'official' | 'provisional' | null;
      tcode_false_acceptances: number | null;
      tcode_false_rejections: number | null;
      unsupported_question_pass_rate: number | null;
      /** How much of the dataset the figures cover (rows evaluated, items the judge scored). */
      questions_evaluated: number | null;
      questions_judged: number | null;
      /** Questions whose searches fell back to keyword-only retrieval; null for runs older than this count. */
      lexical_only_questions: number | null;
      regressions: EvaluationRegression[];
      /** Why the run was not compared with the accepted run; null when it was. */
      comparison_skipped: string | null;
    };

/** GET /admin/operations: live health of answers, models, ingestion and the server (this backend process). */
export interface OperationsSnapshot {
  generated_at: string;
  window_minutes: number;
  questions: {
    in_progress: number;
    waiting: number;
    last_15m: number;
    last_60m: number;
    since_start: number;
    by_outcome_15m: Record<string, number>;
  };
  /** Answers that used keyword search only because the embedding model was unavailable. */
  degraded: { last_15m: number; share_15m: number | null };
  /** Questions that got no answer because no provider was available. */
  unavailable: { last_15m: number; share_15m: number | null };
  /** Questions whose answer failed with an error (the stream ended in "Generation interrupted"). */
  failed: { last_15m: number; share_15m: number | null };
  retrieval: { p50_ms: number | null; p95_ms: number | null; samples_15m: number };
  providers: ProviderHealth[];
  /** Read from the database; every figure is null when it could not be read (`available` false). */
  ingestion: {
    available: boolean;
    tasks: Record<string, number> | null;
    jobs: Record<string, number> | null;
    oldest_queued_seconds: number | null;
    live_workers: number | null;
    chunks_per_minute_60m: number | null;
  };
  embedding: { query_timeouts_15m: number };
  errors: {
    requests_15m: number;
    http_5xx_15m: number;
    http_5xx_share_15m: number | null;
    unhandled_15m: number;
    recent: RecentError[];
  };
  /** Memory is measured against the container limit when there is one, else the host. */
  resources: {
    process_cpu_percent: number | null;
    system_cpu_percent: number | null;
    process_memory_bytes: number | null;
    memory_used_ratio: number | null;
    memory_limit_bytes: number | null;
  };
  evaluation: OperationsEvaluation;
  alerts: OperationsAlert[];
}

export interface AdminSecurityControls {
  registration_enabled: boolean;
  login_max_failures: number;
  unlock_key_ttl_minutes: number;
}

export interface LoginLockout {
  id: string;
  name: string;
  email: string;
  account_type: string;
  locked_at: string | null;
  key_expires_at: string | null;
}

const adminSecurityRequest = async <T>(path: string, init?: RequestInit): Promise<T> => {
  const resp = await authFetch(`${API_BASE_URL}/admin${path}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...authHeaders(), ...init?.headers },
  });
  const body = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new ApiError(body.detail || 'Could not update authentication controls.', resp.status);
  return body as T;
};

export const apiAdminGetSecurityControls = (): Promise<AdminSecurityControls> =>
  adminSecurityRequest('/security-controls');

export const apiAdminSetRegistration = (registration_enabled: boolean): Promise<{ registration_enabled: boolean }> =>
  adminSecurityRequest('/security-controls/registration', {
    method: 'PUT', body: JSON.stringify({ registration_enabled }),
  });

// The header bell and the Dashboard load this in the same turn; they share one request (services/coalesce.ts).
export const apiAdminListLoginLockouts: () => Promise<{ users: LoginLockout[] }> = coalesceSameTurn(() =>
  adminSecurityRequest('/login-lockouts'));

export const apiAdminIssueLoginUnlockKey = (userId: string): Promise<{ user_id: string; email: string; key: string; expires_at: string }> =>
  adminSecurityRequest(`/users/${encodeURIComponent(userId)}/login-unlock-key`, { method: 'POST' });

// ---- BRIM knowledge folders (Super Admin only; docs/superpowers/specs/2026-11-24-brim-knowledge-folders-design.md)

export type BrimCategoryId = 'som' | 'cc' | 'ci' | 'fica' | 'cm' | 'rar' | 'cross_module' | 'unclassified';
/** Preliminary keyword evidence for one topic; never verified knowledge. */
export type BrimTopicStatus = 'matching' | 'requires_verification' | 'limited' | 'none';

export interface BrimCoverage {
  basis: 'keyword_evidence';
  percent: number;
  total: number;
  matching: number;
  requires_verification: number;
  limited: number;
  none: number;
  awaiting_classification: number;
}

export interface BrimFolderStats {
  documents: number;
  pages: number;
  chunks: number;
  size_bytes: number;
  awaiting_classification: number;
  failed: number;
}

export interface BrimCategorySummary extends BrimFolderStats {
  id: BrimCategoryId;
  name: string;
  coverage: BrimCoverage | null;
}

export interface BrimQueueState {
  reclassify_running: boolean;
  queued: number;
}

export interface BrimSummary extends BrimQueueState {
  categories: BrimCategorySummary[];
  totals: BrimFolderStats & { preliminary_coverage_percent: number };
  classifier_version: string;
  taxonomy_version: string;
  last_classified_at: string | null;
}

export interface BrimTopic {
  id: string;
  label: string;
  status: BrimTopicStatus;
  matched_chunks: number;
  authoritative_chunks: number;
  min_chunks: number;
}

export interface BrimFolderDocument {
  id: string;
  title: string;
  filename: string;
  status: string;
  pages: number;
  chunks: number;
  size_bytes: number;
  source_tier: string;
  category: BrimCategoryId;
  auto_category: BrimCategoryId | null;
  reason: 'classified' | 'weak_evidence' | 'not_chunked' | 'awaiting_classification' | null;
  confidence: number | null;
  source: 'auto' | 'manual';
  state: 'pending' | 'classified' | 'failed';
  last_error: string | null;
  awaiting_classification: boolean;
  duplicate_of: string | null;
  classified_at: string | null;
  secondary_modules: string[];
}

/** One folder. Here `documents` is the list itself (its length is the folder's document count). */
export interface BrimFolder extends Omit<BrimFolderStats, 'documents'>, BrimQueueState {
  id: BrimCategoryId;
  name: string;
  coverage: BrimCoverage | null;
  topics: BrimTopic[];
  documents: BrimFolderDocument[];
  classifier_version: string;
  taxonomy_version: string;
}

const adminKnowledgeRequest = async <T>(path: string, init?: RequestInit): Promise<T> => {
  const resp = await authFetch(`${API_BASE_URL}/knowledge/brim${path}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...authHeaders(), ...init?.headers },
  });
  const body = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new ApiError(body.detail || 'Could not load BRIM knowledge.', resp.status);
  return body as T;
};

export const apiBrimCategories = (): Promise<BrimSummary> => adminKnowledgeRequest('/categories');

export const apiBrimFolder = (id: BrimCategoryId | string): Promise<BrimFolder> =>
  adminKnowledgeRequest(`/categories/${encodeURIComponent(id)}`);

export const apiMoveDocumentCategory = (
  documentId: string,
  category: BrimCategoryId | null,
): Promise<{ document_id: string; category: BrimCategoryId; auto_category: BrimCategoryId; source: 'auto' | 'manual' }> =>
  adminKnowledgeRequest(`/documents/${encodeURIComponent(documentId)}/category`, {
    method: 'PATCH',
    body: JSON.stringify({ category }),
  });

export const apiReclassifyBrim = (): Promise<{ status: 'queued'; queued: number }> =>
  adminKnowledgeRequest('/reclassify', { method: 'POST' });

/** Admin only: the live model and threshold settings shown on the System tab. */
export const apiGetSystemConfig = async (): Promise<SystemConfig> => {
  const resp = await authFetch(`${API_BASE_URL}/rag-inspect/system-config`, {
    headers: { ...authHeaders() },
  });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(errorData.detail || 'Failed to load system configuration');
  }
  return resp.json();
};

// ---------------------------------------------------------------- LLM provider monitoring (admin only)

export type LlmProviderName = 'groq' | 'gemini' | 'openrouter';
export type CircuitState = 'closed' | 'open' | 'half_open';

export interface LlmCircuit {
  provider: LlmProviderName;
  state: CircuitState;
  enabled: boolean;
  consecutive_failures: number;
  failure_threshold: number;
  cooldown_seconds: number;
  opened_at: number | null;
  retry_at: number | null;
  probe_in_progress: boolean;
  times_opened: number;
  last_failure_at: number | null;
  last_failure_category: string | null;
}

export interface LlmModelHealth {
  model: string;
  status: 'healthy' | 'degraded' | 'unavailable' | 'cooling_down' | 'excluded' | 'unknown';
  excluded_reason: string | null;
  free_tier: boolean;
  priced: boolean;
  offered_by_provider: boolean | null;
  keys_cooling_down: number[];
  requests: number;
  failures: number;
  success_rate: number | null;
  avg_latency_ms: number | null;
  last_success_at: number | null;
}

/** The last active (unbilled) check of a provider; keys are reported by ordinal, never by value. */
export interface LlmActiveCheck {
  checked_at: number;
  keys: { key: number; status: string; latency_ms: number | null }[];
  reachable: boolean | null;
  authenticated_keys: number;
  rejected_keys: number;
  models: Record<string, boolean | null>;
  latency_ms: number | null;
}

export interface LlmProviderHealth {
  provider: LlmProviderName;
  status: 'healthy' | 'degraded' | 'down' | 'not_configured' | 'unknown';
  reasons: string[];
  allowed: boolean;
  key_count: number;
  circuit: LlmCircuit;
  last_success_at: number | null;
  last_failure_at: number | null;
  last_failure_category: string | null;
  avg_latency_ms: number | null;
  success_rate: number | null;
  requests: number;
  failures: number;
  active_check: LlmActiveCheck | null;
  models: LlmModelHealth[];
}

export interface LlmProvidersHealth {
  providers: LlmProviderHealth[];
  provider_order: LlmProviderName[];
  routing_strategy: string;
  health_check_interval_seconds: number;
  state_shared_across_workers: boolean;
  generated_at: number;
}

export interface LlmUsageTotals {
  requests: number;
  successes: number;
  failures: number;
  provider_failures: number;
  fallback_answers: number;
  input_tokens: number;
  output_tokens: number;
  estimated_cost_usd: number;
  calls_with_unknown_cost: number;
  calls_with_estimated_tokens: number;
  avg_latency_ms: number | null;
  success_rate: number | null;
}

export interface LlmModelUsage extends LlmUsageTotals {
  provider: LlmProviderName;
  model: string;
  priced: boolean;
}

export interface LlmBudgetPeriod {
  limit_usd: number | null;
  estimated_spent_usd: number;
  exhausted: boolean;
}

export interface LlmProvidersMetrics {
  providers: Partial<Record<LlmProviderName, LlmUsageTotals>>;
  models: LlmModelUsage[];
  budget: { daily: LlmBudgetPeriod; monthly: LlmBudgetPeriod; exhausted: boolean; pricing_configured: boolean };
  cost_is_estimate: boolean;
  notes: string[];
  state_shared_across_workers: boolean;
  /** Epoch seconds the counters started (without Redis: when this backend process started). */
  counting_since?: number;
  generated_at: number;
}

const llmAdminRequest = async <T,>(path: string, init: RequestInit = {}, failure = 'Failed to load LLM provider status'): Promise<T> => {
  const resp = await authFetch(`${API_BASE_URL}/admin/llm${path}`, { ...init, headers: { ...authHeaders() } });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(typeof errorData.detail === 'string' ? errorData.detail : failure);
  }
  return resp.json();
};

/** Admin only: provider and model health, circuit state and the routing order. */
export const apiGetLlmProvidersHealth = () => llmAdminRequest<LlmProvidersHealth>('/providers/health');

/** Admin only: requests, failures, fallbacks, latency, tokens and estimated cost per provider and model. */
export const apiGetLlmProvidersMetrics = () => llmAdminRequest<LlmProvidersMetrics>('/providers/metrics');

/** Admin only: run an unbilled active health check now (throttled server-side to one per 30 s). */
export const apiRunLlmHealthCheck = () =>
  llmAdminRequest<LlmProvidersHealth>('/providers/health/check', { method: 'POST' }, 'Health check failed');

/** Admin only: close the provider's circuit and clear its key/model cooldowns (audited). */
export const apiResetLlmProvider = (provider: LlmProviderName) =>
  llmAdminRequest<{ reset: LlmProviderName; breaker: LlmCircuit }>(`/providers/${provider}/reset`, { method: 'POST' }, 'Reset failed');

// ---------------------------------------------------------------- LLM resources & quotas (admin only)

export type LlmLimitName = 'max_concurrent' | 'rpm' | 'tpm' | 'daily_tokens';
/** A configured limit: a whole number, or 'unlimited' (explicitly no limit). Absent = not configured. */
export type LlmLimitValue = number | 'unlimited';
export type LlmLimitTable = Partial<Record<string, Partial<Record<LlmLimitName, LlmLimitValue>>>>;
/** limited: value enforced; unlimited: explicitly no limit; not_configured: nothing enforced here, the provider's own quota is unknown. */
export interface LlmLimitDetail {
  state: 'limited' | 'unlimited' | 'not_configured';
  value: number | null;
  source: 'environment' | 'admin' | null;
}
/** Live use of one API key; null = unknown (the shared store could not be read). */
export interface LlmKeyUsage {
  in_flight: number | null;
  requests_this_minute: number | null;
  tokens_this_minute: number | null;
  tokens_today: number | null;
}
export type LlmRoutingStrategy = 'priority' | 'adaptive' | 'scored';

export interface LlmResourceKey {
  label: string;
  slot: string;
  ordinal: number;
  state: 'available' | 'cooling_down' | 'rejected';
  cooldown_seconds: number;
  models_cooling_down: number;
  quota_group: string;
  last_success_at: number | null;
  last_failure_at: number | null;
  last_failure_category: string | null;
  successes: number;
  failures: number;
  /** The key's own limits (on top of the provider's). Optional for older backends. */
  limits?: Record<LlmLimitName, LlmLimitDetail>;
  usage?: LlmKeyUsage;
  remaining?: Record<LlmLimitName, number | null>;
}

export interface LlmQuotaGroup {
  group: string;
  requests_this_minute: number;
  tokens_this_minute: number;
  tokens_today: number;
  remaining: Record<'rpm' | 'tpm' | 'daily_tokens', number | null>;
  keys: string[];
}

export interface LlmResourceProvider {
  provider: LlmProviderName;
  enabled: boolean;
  configured: boolean;
  models: string[];
  model_scores: { model: string; score: number }[];
  keys: LlmResourceKey[];
  keys_available: number;
  limits: Record<LlmLimitName, number | null>;
  limit_details?: Record<LlmLimitName, LlmLimitDetail>;
  concurrency_remaining?: number | null;
  quota_groups: LlmQuotaGroup[];
  circuit: LlmCircuit;
  in_flight: number;
  users: number;
}

export interface LlmResourceStats {
  refusals: Record<string, number>;
  exhaustion: Record<string, number>;
  queue: Record<string, number>;
  global_in_flight: number;
  last_exhausted_at: number | null;
  last_exhausted_reason: string | null;
}

export interface LlmResourcesOverview {
  providers: LlmResourceProvider[];
  provider_scores: { provider: LlmProviderName; score: number }[];
  routing_strategy: LlmRoutingStrategy;
  queue: { size: number; max_size: number; enabled: boolean };
  stats: LlmResourceStats;
  state_shared_across_workers: boolean;
  accounting_pending: number;
  redis_fallbacks?: { count: number; last_at: number | null };
  shared_state?: LlmSharedState;
  notes: string[];
  generated_at: number;
}

export interface LlmUserLimits {
  daily_tokens: number;
  monthly_tokens: number;
  max_concurrent: number;
  priority: number;
}

export interface LlmResourceUser {
  user_id: string;
  email: string | null;
  name: string | null;
  is_admin: boolean;
  calls: number;
  successes: number;
  failures: number;
  input_tokens: number;
  output_tokens: number;
  day_tokens: number;
  month_tokens: number;
  last_call_at: string | null;
  limits: LlmUserLimits;
  has_own_limits: boolean;
  in_flight: number;
  remaining_today: number | null;
  remaining_this_month: number | null;
  approaching_limit: boolean;
  priority_label: string;
}

export interface LlmResourceUsers {
  users: LlmResourceUser[];
  defaults: { daily_tokens: number; monthly_tokens: number; max_concurrent: number };
  generated_at: number;
}

export interface LlmResourceRouting {
  hours: number;
  requests: number;
  avg_calls_per_request: number | null;
  providers: {
    provider: LlmProviderName;
    calls: number;
    successes: number;
    failures: number;
    fallback_answers: number;
    avg_latency_ms: number | null;
  }[];
  event_counts: { kind: string; reason: string | null; count: number }[];
  recent_events: { kind: string; reason: string | null; user_id: string | null; at: string; detail: Record<string, unknown> | null }[];
  queue_size: number;
  generated_at: number;
}

export interface LlmResourceSettings {
  user_daily_tokens: number;
  user_monthly_tokens: number;
  user_max_concurrent: number;
  global_max_concurrent: number;
  request_token_estimate: number;
  fair_share: number;
  queue_enabled: boolean;
  queue_max_wait_seconds: number;
  queue_max_per_user: number;
  queue_max_size: number;
  queue_max_retries: number;
  provider_limits: LlmLimitTable;
  /** Per API key slot ("groq" = key 1, "groq#1" = key 2, ...). */
  key_limits?: LlmLimitTable;
  quota_groups: Record<string, string>;
  provider_enabled: Partial<Record<LlmProviderName, boolean>>;
  provider_priority: LlmProviderName[];
  model_priority: Partial<Record<LlmProviderName, string[]>>;
  routing_weights: Record<string, number>;
  routing_strategy: LlmRoutingStrategy;
  overridden?: string[];
  queue_fairness_seconds?: number;
}

export interface LlmUserLimitsInput {
  daily_tokens: number | null;
  monthly_tokens: number | null;
  max_concurrent: number | null;
  priority: number;
}

const llmResourcesRequest = async <T,>(path: string, init: RequestInit = {}, failure = 'Failed to load LLM resources'): Promise<T> => {
  const headers: Record<string, string> = { ...authHeaders() };
  if (init.body) headers['Content-Type'] = 'application/json';
  const resp = await authFetch(`${API_BASE_URL}/admin/llm/resources${path}`, { ...init, headers });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(typeof errorData.detail === 'string' ? errorData.detail : failure);
  }
  return resp.json();
};

/** Admin only: providers, API keys (by ordinal, never the key), quota groups, live capacity and the queue. */
export const apiGetLlmResources = () => llmResourcesRequest<LlmResourcesOverview>('');
/** Admin only: per-user usage this month with live in-flight answers and remaining budget. */
export const apiGetLlmResourceUsers = () => llmResourcesRequest<LlmResourceUsers>('/users');
/** Admin only: calls, fallbacks, latency and resource events over the last `hours`. */
export const apiGetLlmResourceRouting = (hours = 24) => llmResourcesRequest<LlmResourceRouting>(`/routing?hours=${hours}`);
export interface LlmResourceSettingsResponse {
  effective: LlmResourceSettings;
  environment: LlmResourceSettings;
  /** The administrators' own limit values (what the form edits); everything else is inherited. */
  admin_overrides?: { provider_limits: LlmLimitTable; key_limits: LlmLimitTable };
  limit_sources?: Record<string, Partial<Record<LlmLimitName, 'environment' | 'admin'>>>;
  /** Configured API keys by slot and label, never the key itself. */
  key_slots?: { slot: string; label: string; provider: LlmProviderName }[];
}
export const apiGetLlmResourceSettings = () => llmResourcesRequest<LlmResourceSettingsResponse>('/settings');
/** Admin only: replace the stored overrides (a null value returns to the environment value). Audited. */
export const apiPutLlmResourceSettings = (overrides: Partial<Record<keyof LlmResourceSettings, unknown>>) =>
  llmResourcesRequest<LlmResourceSettingsResponse>(
    '/settings',
    { method: 'PUT', body: JSON.stringify(overrides) },
    'Could not save the settings',
  );
/** Admin only: one user's limits (null = the default, 0 = no limit) and priority (0 low, 1 normal, 2 high). */
export const apiPutLlmUserLimits = (userId: string, limits: LlmUserLimitsInput) =>
  llmResourcesRequest<unknown>(
    `/users/${encodeURIComponent(userId)}/limits`,
    { method: 'PUT', body: JSON.stringify(limits) },
    'Could not save the limits',
  );
export const apiDeleteLlmUserLimits = (userId: string) =>
  llmResourcesRequest<unknown>(`/users/${encodeURIComponent(userId)}/limits`, { method: 'DELETE' }, 'Could not reset the limits');

// ---------------------------------------------------------------- GitHub knowledge ingestion (admin only)

export interface GhRepository {
  id: string;
  url: string;
  owner: string;
  name: string;
  full_name: string;
  enabled: boolean;
  branch_mode: 'default' | 'linked' | 'all';
  access_status: 'unchecked' | 'accessible' | 'not_found' | 'no_access' | 'rate_limited' | 'error';
  is_private: boolean | null;
  default_branch: string | null;
  license: string | null;
  description: string | null;
  source: 'manual' | 'file' | 'linked';
  branches_known: number;
  branch_commits: Record<string, string>;
  last_checked_at: string | null;
  last_ingested_at: string | null;
  created_at: string | null;
}

export interface GhCrawlSettings {
  max_depth: number;
  max_urls_per_job: number;
  max_file_bytes: number;
  max_branches_per_repo: number;
  follow_linked_repositories: boolean;
  max_linked_repositories: number;
  follow_external_links: boolean;
  approved_external_domains: string;
  max_external_depth: number;
  include_source_code: boolean;
  request_delay_ms: number;
  /** Approved domains that the deployment allowlist also permits (read-only). */
  effective_external_domains: string[];
}

export interface GhJobSummary {
  id: string;
  status: 'queued' | 'running' | 'paused' | 'stopped' | 'completed' | 'failed';
  mode: 'sync' | 'full';
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  paused_at: string | null;
  limit_reached: boolean;
  repositories_total: number;
  repositories_done: number;
  linked_repositories: number;
  branches_discovered: number;
  folders_discovered: number;
  files_discovered: number;
  links_discovered: number;
  links_processed: number;
  nested_links_processed: number;
  external_processed: number;
  files_extracted: number;
  files_unchanged: number;
  duplicates: number;
  documents_registered: number;
  documents_removed: number;
  failed: number;
  skipped: number;
}

export interface GhJobProgress extends GhJobSummary {
  current_url: string | null;
  current_repository: string | null;
  current_depth: number | null;
  api_blocked_until: string | null;
  progress_percent: number;
  links_total: number;
  links_open: number;
  links_by_status: Record<string, number>;
  links_by_kind: Record<string, number>;
  repositories_processing: string[];
  knowledge_base: { documents_by_status: Record<string, number>; chunks: number };
  records: { discovered_links: number; relationships: number; resources: number; chunks: number };
  error: string | null;
}

export interface GhOverview {
  enabled: boolean;
  token_configured: boolean;
  repositories: GhRepository[];
  settings: GhCrawlSettings;
  job: GhJobProgress | null;
  active: boolean;
}

export interface GhLink {
  id: string;
  url: string;
  kind: string;
  status: string;
  depth: number;
  external_depth: number;
  parent_url: string | null;
  repository: string | null;
  branch: string | null;
  path: string | null;
  skip_reason: string | null;
  error: string | null;
  http_status: number | null;
  attempts: number;
  discovered_at: string | null;
  processed_at: string | null;
}

export interface GhResource {
  id: string;
  source_url: string;
  parent_url: string | null;
  repository: string | null;
  branch: string | null;
  commit_sha: string | null;
  path: string | null;
  title: string | null;
  content_type: string | null;
  category: string | null;
  status: string;
  document_id: string | null;
  kb_status: string | null;
  updated_at: string | null;
}

export interface GhLogEntry {
  at: string | null;
  level: string;
  event: string;
  message: string | null;
  url: string | null;
}

export interface GhAddResult {
  added: GhRepository[];
  existing: GhRepository[];
  invalid: { url: string; reason: string }[];
}

const GH_BASE = '/admin/github-ingestion';

const ghRequest = async <T,>(path: string, init: RequestInit = {}, failure = 'GitHub ingestion request failed'): Promise<T> => {
  const isForm = init.body instanceof FormData;
  const headers: Record<string, string> = { ...authHeaders() };
  if (init.body && !isForm) headers['Content-Type'] = 'application/json';
  const resp = await authFetch(`${API_BASE_URL}${GH_BASE}${path}`, { ...init, headers });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(typeof errorData.detail === 'string' ? errorData.detail : failure);
  }
  return resp.json();
};

const json = (method: string, body?: unknown): RequestInit => ({ method, body: body === undefined ? undefined : JSON.stringify(body) });

export const apiGhOverview = () => ghRequest<GhOverview>('/overview');
/** Stores URLs only: nothing is fetched until START INGESTION. */
export const apiGhAddRepositories = (urls: string[]) => ghRequest<GhAddResult>('/repositories', json('POST', { urls }));
export const apiGhUploadRepositories = (file: File) => {
  const form = new FormData();
  form.append('file', file);
  return ghRequest<GhAddResult>('/repositories/upload', { method: 'POST', body: form });
};
export const apiGhUpdateRepository = (id: string, patch: { enabled?: boolean; branch_mode?: GhRepository['branch_mode'] }) =>
  ghRequest<GhRepository>(`/repositories/${id}`, json('PATCH', patch));
export const apiGhRemoveRepository = (id: string) => ghRequest<{ removed: string }>(`/repositories/${id}`, json('DELETE'));
export const apiGhValidateRepositories = (ids?: string[]) =>
  ghRequest<{ repositories: GhRepository[]; api_calls: number }>('/repositories/validate', json('POST', { ids: ids ?? null }));
export const apiGhSaveSettings = (patch: Partial<GhCrawlSettings>) => ghRequest<GhCrawlSettings>('/settings', json('PUT', patch));
export const apiGhStartJob = (mode: 'sync' | 'full') => ghRequest<GhJobProgress>('/jobs', json('POST', { mode }));
export const apiGhJobAction = (jobId: string, action: 'pause' | 'resume' | 'stop' | 'retry-failed') =>
  ghRequest<GhJobProgress>(`/jobs/${jobId}/${action}`, json('POST'));
export const apiGhJob = (jobId: string) => ghRequest<GhJobProgress>(`/jobs/${jobId}`);
export const apiGhJobs = () => ghRequest<{ jobs: GhJobSummary[] }>('/jobs');
export const apiGhLinks = (jobId: string, query: { status?: string; kind?: string; search?: string; offset?: number; limit?: number }) => {
  const params = new URLSearchParams();
  Object.entries(query).forEach(([key, value]) => {
    if (value !== undefined && value !== '') params.set(key, String(value));
  });
  return ghRequest<{ total: number; items: GhLink[] }>(`/jobs/${jobId}/links?${params}`);
};
export const apiGhLogs = (jobId: string) => ghRequest<{ logs: GhLogEntry[] }>(`/jobs/${jobId}/logs`);
export const apiGhResources = (query: { search?: string; offset?: number; limit?: number }) => {
  const params = new URLSearchParams();
  Object.entries(query).forEach(([key, value]) => {
    if (value !== undefined && value !== '') params.set(key, String(value));
  });
  return ghRequest<{ total: number; items: GhResource[] }>(`/resources?${params}`);
};

/** Admin only: live operational figures and active alerts (the Operations card on the System tab). */
export const apiGetOperations = async (): Promise<OperationsSnapshot> => {
  const resp = await authFetch(`${API_BASE_URL}/admin/operations`, {
    headers: { ...authHeaders() },
  });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(errorData.detail || 'Failed to load operations');
  }
  return resp.json();
};

export const apiGetRAGInspectionDocuments = async (): Promise<any> => {
  const resp = await authFetch(`${API_BASE_URL}/rag-inspect/documents`, {
    headers: { ...authHeaders() },
  });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(errorData.detail || 'Failed to fetch knowledge base inspection status');
  }
  return resp.json();
};

export const apiTestSimilaritySearch = async (
  query: string,
  top_k: number = 10,
  include_web_search: boolean = false
): Promise<any> => {
  const resp = await authFetch(`${API_BASE_URL}/rag-inspect/similarity-search`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ query, top_k, include_web_search }),
  });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(errorData.detail || 'Failed to run similarity search inspection');
  }
  return resp.json();
};

export const apiTriggerIngest = async (): Promise<any> => {
  const resp = await authFetch(`${API_BASE_URL}/admin/documents/ingest`, {
    method: 'POST',
    headers: { ...authHeaders() },
  });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(errorData.detail || 'Failed to trigger document ingestion');
  }
  return resp.json();
};




// ==========================================
// Organisation Portal API (docs/ORGANISATION_PORTAL.md)
// ==========================================

/** Builds an ApiError from a failed response, surfacing FastAPI's string `detail` when present. */
const errorFromResponse = async (resp: Response, fallback: string, sessionEnds: boolean): Promise<ApiError> => {
  const body = (await resp.json().catch(() => null)) as Record<string, unknown> | null;
  const detail = typeof body?.detail === 'string' && body.detail.trim() ? body.detail : null;
  const message = resp.status === 401 && sessionEnds ? SESSION_EXPIRED : detail ?? fallback;
  return new ApiError(message, resp.status, body ?? undefined);
};

interface OrgRequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE';
  body?: unknown;
  /** Send the stored token. Public organisation endpoints leave it off. */
  auth?: boolean;
}

/** JSON request helper for the organisation endpoints. Resolves to undefined for 204 responses. */
const orgRequest = async <T>(path: string, fallback: string, options: OrgRequestOptions = {}): Promise<T> => {
  const { method = 'GET', body, auth = true } = options;
  const headers: Record<string, string> = { ...(auth ? authHeaders() : {}) };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const resp = await fetchBackend(`${API_BASE_URL}${path}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!resp.ok) throw await errorFromResponse(resp, fallback, auth);
  if (resp.status === 204) return undefined as T;
  const text = await resp.text();
  return (text ? JSON.parse(text) : undefined) as T;
};

const withQuery = (path: string, params: Record<string, string | number | undefined | null>): string => {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') query.set(key, String(value));
  }
  const qs = query.toString();
  return qs ? `${path}?${qs}` : path;
};

// --- Public organisation endpoints ---

/** POST /org/requests: the server answers the same way for every request, also for duplicates. */
export const apiOrgSubmitRequest = (payload: OrgRequestPayload): Promise<{ status: string }> =>
  orgRequest('/org/requests', 'We could not send your request. Please try again.', {
    method: 'POST',
    body: payload,
    auth: false,
  });

/** POST /org/activation/verify */
export const apiOrgVerifyActivation = (code: string): Promise<ActivationCodeDetails> =>
  orgRequest('/org/activation/verify', ACTIVATION_CODE_INVALID, { method: 'POST', body: { code }, auth: false });

/** POST /org/activation/complete: creates the owner account and returns its session. */
export const apiOrgCompleteActivation = (code: string, name: string, password: string): Promise<AuthTokenResponse> =>
  orgRequest('/org/activation/complete', ACTIVATION_CODE_INVALID, {
    method: 'POST',
    body: { code, name, password },
    auth: false,
  });

/** POST /org/auth/login: organisation accounts only. */
export const apiOrgLogin = (email: string, password: string, unlockKey?: string, mfaCode?: string): Promise<AuthTokenResponse> =>
  orgRequest('/org/auth/login', 'Invalid email or password', {
    method: 'POST', body: { email, password, ...(unlockKey ? { unlock_key: unlockKey } : {}), ...(mfaCode ? { mfa_code: mfaCode } : {}) }, auth: false,
  });

/** POST /auth/change-password: returns a new session; older tokens are revoked. */
export const apiChangePassword = (currentPassword: string, newPassword: string): Promise<AuthTokenResponse> =>
  orgRequest('/auth/change-password', 'Could not change your password.', {
    method: 'POST',
    body: { current_password: currentPassword, new_password: newPassword },
  });

// --- Organisation member endpoints ---

export const apiOrgGetMe = (): Promise<OrgMe> => orgRequest('/org/me', 'Could not load your organisation.');

export const apiOrgGetCategories = (): Promise<KnowledgeCategory[]> =>
  orgRequest('/org/knowledge/categories', 'Could not load knowledge topics.');

export const apiOrgListKnowledge = (
  params: { category?: string; q?: string; limit?: number; offset?: number } = {},
): Promise<KnowledgeListResponse> => orgRequest(withQuery('/org/knowledge', params), 'Could not load shared answers.');

/** POST /org/knowledge. "Already shared" comes back as an ApiError with status 409. */
export const apiOrgShareAnswer = (messageId: string): Promise<SharedAnswerDetail> =>
  orgRequest('/org/knowledge', 'Could not share this answer.', { method: 'POST', body: { message_id: messageId } });

export const apiOrgGetAnswer = (id: string): Promise<SharedAnswerDetail> =>
  orgRequest(`/org/knowledge/${encodeURIComponent(id)}`, 'Could not load this answer.');

export const apiOrgUpdateAnswerCategory = (id: string, category: string): Promise<SharedAnswerDetail> =>
  orgRequest(`/org/knowledge/${encodeURIComponent(id)}`, 'Could not change the topic.', {
    method: 'PATCH',
    body: { category },
  });

export const apiOrgDeleteAnswer = (id: string): Promise<void> =>
  orgRequest(`/org/knowledge/${encodeURIComponent(id)}`, 'Could not remove this answer.', { method: 'DELETE' });

/** POST (like) or DELETE (unlike) /org/knowledge/{id}/like; both are idempotent. */
export const apiOrgSetLike = (id: string, liked: boolean): Promise<{ liked: boolean; like_count: number }> =>
  orgRequest(`/org/knowledge/${encodeURIComponent(id)}/like`, 'Could not update your like.', {
    method: liked ? 'POST' : 'DELETE',
  });

export const apiOrgAddComment = (id: string, body: string): Promise<SharedAnswerComment> =>
  orgRequest(`/org/knowledge/${encodeURIComponent(id)}/comments`, 'Could not post your comment.', {
    method: 'POST',
    body: { body },
  });

export const apiOrgDeleteComment = (id: string, commentId: string): Promise<void> =>
  orgRequest(
    `/org/knowledge/${encodeURIComponent(id)}/comments/${encodeURIComponent(commentId)}`,
    'Could not delete the comment.',
    { method: 'DELETE' },
  );

export const apiOrgGetSharedMessageIds = (): Promise<{ message_ids: string[] }> =>
  orgRequest('/org/knowledge/shared-message-ids', 'Could not load shared answers.');

// --- Organisation admin endpoints (org_role owner or admin) ---

export const apiOrgAdminListMembers = (): Promise<OrgMember[]> =>
  orgRequest('/org/admin/members', 'Could not load members.');

/** The admin chooses the e-mail and starting password; the server never sends the password back. */
export const apiOrgAdminCreateMember = (member: {
  name: string;
  email: string;
  password: string;
  org_role: Exclude<OrgRole, 'owner'>;
}): Promise<OrgMemberCreated> =>
  orgRequest('/org/admin/members', 'Could not add the member.', { method: 'POST', body: member });

export const apiOrgAdminUpdateMember = (
  id: string,
  changes: { org_role?: Exclude<OrgRole, 'owner'>; is_active?: boolean },
): Promise<OrgMember | undefined> =>
  orgRequest(`/org/admin/members/${encodeURIComponent(id)}`, 'Could not update the member.', {
    method: 'PATCH',
    body: changes,
  });

/** Sets a password the admin chose; returns the updated member (the password is never sent back). */
export const apiOrgAdminResetPassword = (id: string, password: string): Promise<OrgMember> =>
  orgRequest(`/org/admin/members/${encodeURIComponent(id)}/reset-password`, 'Could not reset the password.', {
    method: 'POST',
    body: { password },
  });

export const apiOrgAdminGetActivity = (): Promise<OrgActivity> =>
  orgRequest('/org/admin/activity', 'Could not load activity.');

export const apiOrgAdminUpdateOrganisation = (changes: {
  name?: string;
  contact_email?: string;
}): Promise<Partial<OrgSummary> | undefined> =>
  orgRequest('/org/admin/organisation', 'Could not save the organisation settings.', {
    method: 'PATCH',
    body: changes,
  });

// --- Super Admin: organisations and individual users ---

const listAllOrganisations = coalesceSameTurn(
  (): Promise<AdminOrganisation[]> => orgRequest('/admin/organisations', 'Could not load organisations.'),
);

/** The unfiltered list is shared by callers in the same turn (header bell and Dashboard; services/coalesce.ts). */
export const apiAdminListOrganisations = (status?: OrganisationStatus | ''): Promise<AdminOrganisation[]> =>
  status ? orgRequest(withQuery('/admin/organisations', { status }), 'Could not load organisations.') : listAllOrganisations();

export const apiAdminCreateOrganisation = (payload: {
  name: string;
  contact_email: string;
  contact_name?: string;
  admin_name: string;
  admin_email: string;
}): Promise<AdminOrganisationIssued> =>
  orgRequest('/admin/organisations', 'Could not create the organisation.', { method: 'POST', body: payload });

export const apiAdminApproveOrganisation = (
  id: string,
  admin: { admin_name: string; admin_email: string },
): Promise<AdminOrganisationIssued> =>
  orgRequest(`/admin/organisations/${encodeURIComponent(id)}/approve`, 'Could not approve the request.', {
    method: 'POST',
    body: admin,
  });

export const apiAdminRejectOrganisation = (id: string): Promise<unknown> =>
  orgRequest(`/admin/organisations/${encodeURIComponent(id)}/reject`, 'Could not reject the request.', {
    method: 'POST',
  });

export const apiAdminReissueActivationCode = (id: string): Promise<IssuedActivationCode> =>
  orgRequest(`/admin/organisations/${encodeURIComponent(id)}/activation-codes`, 'Could not issue a new code.', {
    method: 'POST',
  });

export const apiAdminSetOrganisationStatus = (
  id: string,
  status: Extract<OrganisationStatus, 'active' | 'suspended' | 'deactivated'>,
): Promise<unknown> =>
  orgRequest(`/admin/organisations/${encodeURIComponent(id)}/status`, 'Could not change the status.', {
    method: 'PATCH',
    body: { status },
  });

export const apiAdminGetOrganisation = (id: string): Promise<AdminOrganisationDetail> =>
  orgRequest(`/admin/organisations/${encodeURIComponent(id)}`, 'Could not load the organisation.');

export const apiAdminListIndividualUsers = (
  params: { search?: string; limit?: number; offset?: number } = {},
): Promise<IndividualUsersResponse> => orgRequest(withQuery('/admin/individual-users', params), 'Could not load users.');

export const apiAdminCreateIndividualUser = (body: {
  name: string;
  email: string;
  password: string;
}): Promise<IndividualUser> =>
  orgRequest('/admin/individual-users', 'Could not create the user.', { method: 'POST', body });

export const apiAdminSetUserStatus = (id: string, isActive: boolean): Promise<IndividualUser | undefined> =>
  orgRequest(`/admin/users/${encodeURIComponent(id)}/status`, 'Could not change the account status.', {
    method: 'PATCH',
    body: { is_active: isActive },
  });


export interface MfaStatus { enabled: boolean; enrollment_available: boolean; recovery_codes_remaining: number }
export const apiMfaStatus = (): Promise<MfaStatus> => orgRequest('/auth/mfa', 'Could not load authenticator settings.');
export const apiMfaBegin = (password: string): Promise<{ secret: string; otpauth_uri: string; expires_in: number }> =>
  orgRequest('/auth/mfa/begin', 'Could not start authenticator setup.', { method: 'POST', body: { current_password: password } });
export const apiMfaConfirm = (password: string, code: string): Promise<{ enabled: boolean; recovery_codes: string[]; session: AuthTokenResponse }> =>
  orgRequest('/auth/mfa/confirm', 'Could not confirm authenticator.', { method: 'POST', body: { current_password: password, code } });
export const apiMfaDisable = (password: string, code: string): Promise<{ enabled: boolean; session: AuthTokenResponse }> =>
  orgRequest('/auth/mfa/disable', 'Could not disable authenticator.', { method: 'POST', body: { current_password: password, code } });

// ---- Knowledge Intelligence & notifications ----------------------------------------------------------------------

export interface AppNotification {
  id: string;
  kind: string;
  title: string;
  body: string;
  created_at: string;
  read: boolean;
  snoozed: boolean;
  /** Administrators only. */
  update_id?: string;
  /** Administrators only: an approval request that still waits for a decision. */
  actionable?: boolean;
}

export interface KnowledgeCheck {
  name: string;
  passed: boolean | null;
  mandatory: boolean;
  detail?: unknown;
}

/** Validation limits of the server now (not those of an earlier validation). */
export interface KnowledgeCheckLimits {
  relevance_min: number;
  probe_min_similarity: number;
  probe_top_k: number;
  max_displacement: number;
  max_regression_drop: number;
}

/** Before (published knowledge base) and after (with the staged document) means of one metric. */
export interface KnowledgeMetricComparison { before: number | null; after: number | null; delta: number | null; questions?: number }

export interface KnowledgeEvalPassage {
  rank: number; chunk_id: string; document_id: string | null; title: string; is_new: boolean; grade: number;
  score: number; dense: number | null; lexical: number; snippet: string;
}

export interface KnowledgeEvalQuestion {
  id: string; kind: string; origin: 'document' | 'control' | string; text: string; expected_terms: string[];
  reference: string; source_chunk_id: string | null; anchor: string;
}

export interface KnowledgeEvalRun { metrics: Record<string, number | null>; composite: number | null; top: KnowledgeEvalPassage[] }

export interface KnowledgeEvalFailure { code: string; message: string; metric?: string; origin?: string; measured?: number; required?: number }

export interface KnowledgeEvalPart { questions: number; metrics: Record<string, KnowledgeMetricComparison>; composite: KnowledgeMetricComparison }

/** Document-specific retrieval evaluation, as stored on the update. `status` is "prepared" (questions generated
 * after chunking) until validation runs it ("evaluated"). Every threshold used is in `config`. */
export interface KnowledgeRetrievalEvaluation {
  version: number;
  status: 'prepared' | 'evaluated' | string;
  document_id: string | null;
  prepared_at?: string;
  evaluated_at?: string;
  profile: Partial<Record<'topics' | 'modules' | 'business_objects' | 'tcodes' | 'tables' | 'apis' | 'headings' | 'concepts', string[]>>;
  questions: KnowledgeEvalQuestion[];
  control_questions?: KnowledgeEvalQuestion[];
  metric_definitions?: { name: string; label: string; dimension: string; description: string }[];
  config?: Record<string, unknown> & { top_k?: number; citation_k?: number; max_metric_drop?: number; min_composite_gain?: number;
    max_degraded_share?: number; min_new_content_hit_rate?: number; metric_drop_overrides?: Record<string, number> };
  results?: { question_id: string; origin: string; delta: number | null; degraded: boolean; new_content_rank: number | null;
    baseline: KnowledgeEvalRun; candidate: KnowledgeEvalRun }[];
  summary?: { document: KnowledgeEvalPart; control: KnowledgeEvalPart | null; new_content_hit_rate: number; degraded_questions: number;
    degraded_share: number; verdict: 'improved' | 'maintained' | 'regressed' | 'not_measured' | string };
  failures?: KnowledgeEvalFailure[];
  passed?: boolean;
}

/** Whether the source settings allow processing: `missing` stops an approval, `warnings` do not. Server codes. */
export interface KnowledgeReadiness {
  ready: boolean;
  missing: string[];
  warnings: string[];
}

export interface KnowledgeUpdateSummary {
  id: string;
  ref: string;
  source: { id: string; key: string; name: string } | null;
  title: string;
  classification: string;
  state: string;
  state_changed_at: string | null;
  fingerprint: string;
  sap_product: string | null;
  sap_modules: string[];
  sap_release: string | null;
  published_at: string | null;
  detected_at: string | null;
  relevance: number;
  requires_expert: boolean;
  expires_at: string | null;
  progress: number;
  error_code: string | null;
  approved_via: string | null;
  approved_at: string | null;
  version_id: string | null;
  awaiting_decision: boolean;
  /** Updates that wait for a decision, and failed ones; otherwise null. */
  readiness?: KnowledgeReadiness | null;
}

export interface KnowledgeUpdateDetail extends KnowledgeUpdateSummary {
  summary: string;
  canonical_url: string | null;
  item_key: string;
  analysis: Record<string, unknown> & { conflicts?: { identifier: string; claim: string }[]; unverified_identifiers?: string[];
    changed_identifiers?: string[] };
  evaluation: { checks?: KnowledgeCheck[]; quarantine_reason?: string; expert_confirmed_by?: string; validated_at?: string;
    retrieval_evaluation?: KnowledgeRetrievalEvaluation };
  events: { from: string | null; to: string; actor_type: string; channel: string; at: string | null;
    detail?: { note?: string } | null }[];
  previous_update_ref?: string | null;
  /** Failed updates only. Null values were not recorded. */
  failure?: { stage: string | null; code: string | null; failed_checks: string[]; at: string | null; can_retry: boolean;
    message?: string | null; exception_type?: string | null } | null;
  check_limits?: KnowledgeCheckLimits | null;
  /** Duplicates only. Empty lists: the record it matched no longer exists. */
  duplicate?: {
    content_fingerprint: string;
    file_sha256: string;
    updates: { ref: string; title: string; state: string; url: string | null }[];
    documents: { title: string; filename: string; kb_state: string; update_ref: string | null; url: string | null }[];
  } | null;
  /** Where the update's document is: private staging, published, or removed after a failed or stopped attempt. */
  staging?: { status: KnowledgeStagingStatus; document_id: string | null; chunks: number; kb_state?: string | null } | null;
}

export type KnowledgeStagingStatus = 'none' | 'removed' | 'staging' | 'production' | 'retired';

export interface KnowledgeSourceInfo {
  id: string;
  key: string;
  name: string;
  product_category: string;
  official_location: string | null;
  access_mechanism: string;
  connector_available: boolean;
  authorization_status: string;
  permissions: Record<'discover' | 'collect' | 'store' | 'embed' | 'redistribute' | 'train', boolean>;
  usage_notes: string | null;
  allowed_groups: string[];
  config: { urls?: string[]; sender_addresses?: string[]; keywords?: string[] };
  enabled: boolean;
  sync_interval_hours: number;
  status: string;
  last_checked_at: string | null;
  last_success_at: string | null;
  last_change_at: string | null;
  next_check_at: string | null;
  consecutive_failures: number;
  last_error_code: string | null;
  pending_updates: number;
  last_published_at: string | null;
  freshness: string;
  /** Automatic discovery sources only. */
  discovery?: {
    last_scan: { at: string; found: number; new: number; updated: number; text_error: string | null;
      providers: Record<string, { found: number; error: string | null }> } | null;
    text_extraction_enabled: boolean;
    documents: Record<'pending' | 'checked' | 'no_access' | 'failed', number>;
  } | null;
  /** Catalog values for a known SAP source; they only pre-fill the form. */
  recommended?: { official_location: string; keywords: string[]; usage_notes: string; sync_interval_hours: number;
    access_mechanism: string; permissions: string[] } | null;
  notes_are_placeholder?: boolean;
}

export interface KnowledgeStatus {
  enabled: boolean;
  monitor: { running_here: boolean; active: boolean; paused: boolean; last_tick_at: string | null;
    last_tick_error: string | null; tick_seconds: number; next_source_check_at: string | null };
  email: { provider: string; configured: boolean; status: string | null; checked_at: string | null;
    last_poll_at: string | null; recipients: number; mode: string; reply_authentication_configured: boolean;
    sender_is_recipient: boolean; recipients_without_admin: number; queued: number; undeliverable: number };
  counts: Record<string, number>;
  knowledge_version: { number: number; kind: string; created_at: string | null } | null;
  sources: KnowledgeSourceInfo[];
  resources: { answers: { active: number; waiting: number; limit: number }; approval_expiry_hours: number;
    max_sources_per_tick: number };
}

export interface KnowledgeVersionInfo {
  id: string;
  number: number;
  kind: string;
  update_ref: string | null;
  sap_modules: string[];
  approved_via: string | null;
  chunks_added: number;
  chunks_retired: number;
  created_at: string | null;
  rolled_back_at: string | null;
  can_roll_back: boolean;
  checks: { name: string; passed: boolean | null }[];
}

export interface EmailHistory {
  outbox: { id: string; kind: string; recipient: string; subject: string; status: string; attempts: number;
    last_error_code: string | null; update_ref: string | null; created_at: string | null; sent_at: string | null }[];
  inbound: { id: string; sender: string | null; command: string | null; outcome: string; reason: string | null;
    update_ref: string | null; received_at: string | null }[];
}

/** JSON request to an authenticated endpoint; errors carry the server's short code (e.g. REVISION_CHANGED). */
const jsonRequest = async <T>(path: string, init: RequestInit = {}, fallback = 'The request failed.'): Promise<T> => {
  const isForm = typeof FormData !== 'undefined' && init.body instanceof FormData;
  const resp = await authFetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: { ...(init.body && !isForm ? { 'Content-Type': 'application/json' } : {}), ...authHeaders(), ...(init.headers || {}) },
  });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(typeof errorData.detail === 'string' ? errorData.detail : fallback);
  }
  return resp.json() as Promise<T>;
};

const KI = '/admin/knowledge-intel';

export const apiListNotifications = () =>
  jsonRequest<{ items: AppNotification[]; unread: number }>('/notifications', {}, 'Could not load notifications');
export const apiNotificationAction = (id: string, action: 'read' | 'dismiss' | 'snooze', minutes?: number) =>
  jsonRequest<{ ok: boolean }>(`/notifications/${encodeURIComponent(id)}/${action}`, {
    method: 'POST',
    body: action === 'snooze' ? JSON.stringify({ minutes: minutes ?? 1440 }) : undefined,
  });
export const apiReadAllNotifications = () => jsonRequest<{ marked: number }>('/notifications/read-all', { method: 'POST' });

export const apiKnowledgeStatus = () => jsonRequest<KnowledgeStatus>(`${KI}/status`, {}, 'Could not load the monitoring status');
export const apiKnowledgeUpdates = (state?: string) =>
  jsonRequest<KnowledgeUpdateSummary[]>(`${KI}/updates${state ? `?state=${encodeURIComponent(state)}` : ''}`);
/** `background`: a read the administrator did not ask for (progress, popup); it is not audited as "View details". */
export const apiKnowledgeUpdate = (key: string, background = false) =>
  jsonRequest<KnowledgeUpdateDetail>(`${KI}/updates/${encodeURIComponent(key)}${background ? '?background=true' : ''}`, {}, 'Could not load the update');
export const apiKnowledgeDecision = (key: string, decision: string, fingerprint: string, note?: string) =>
  jsonRequest<{ changed: boolean; update: KnowledgeUpdateSummary }>(`${KI}/updates/${encodeURIComponent(key)}/decision`, {
    method: 'POST',
    body: JSON.stringify({ decision, fingerprint, note }),
  });
/** Permanent; the server accepts archived updates only. */
export const apiKnowledgeDeleteUpdate = (key: string) =>
  jsonRequest<{ deleted: string; document_deleted: boolean }>(`${KI}/updates/${encodeURIComponent(key)}`, { method: 'DELETE' },
    'Could not delete the update');
export const apiKnowledgeVersions = () => jsonRequest<KnowledgeVersionInfo[]>(`${KI}/versions`);
export const apiKnowledgeRollback = (versionId: string) =>
  jsonRequest<{ version: number }>(`${KI}/versions/${encodeURIComponent(versionId)}/rollback`, {
    method: 'POST',
    body: JSON.stringify({ confirm: true }),
  });
export const apiKnowledgeSources = () => jsonRequest<KnowledgeSourceInfo[]>(`${KI}/sources`);
export const apiKnowledgeSaveSource = (id: string | null, body: Record<string, unknown>) =>
  jsonRequest<KnowledgeSourceInfo>(id ? `${KI}/sources/${encodeURIComponent(id)}` : `${KI}/sources`, {
    method: id ? 'PATCH' : 'POST',
    body: JSON.stringify(body),
  });
export const apiKnowledgeSyncSource = (id: string) =>
  jsonRequest<Record<string, unknown>>(`${KI}/sources/${encodeURIComponent(id)}/sync`, { method: 'POST' });
export const apiKnowledgeSyncAll = () => jsonRequest<{ scheduled: number }>(`${KI}/sync`, { method: 'POST' });
export const apiKnowledgeUpload = (sourceId: string, file: File, release?: string) => {
  const form = new FormData();
  form.append('file', file);
  if (release) form.append('release', release);
  return jsonRequest<{ outcome: string; update: KnowledgeUpdateSummary | null }>(
    `${KI}/sources/${encodeURIComponent(sourceId)}/upload`, { method: 'POST', body: form });
};
export const apiKnowledgeMonitor = (action: 'pause' | 'resume') =>
  jsonRequest<{ paused: boolean }>(`${KI}/${action}`, { method: 'POST' });
export const apiKnowledgeTestEmail = () => jsonRequest<{ queued: boolean }>(`${KI}/email/test`, { method: 'POST' });
export const apiKnowledgeEmailHistory = () => jsonRequest<EmailHistory>(`${KI}/email/history`);

// --- The user's own answers waiting for AI capacity (GET/DELETE /api/llm/queue) ----------------------------------

export interface LlmQueueTicket {
  id: string;
  /** 0 = next in line; -1 when no longer in the line (e.g. interrupted). */
  position: number;
  status: 'queued' | 'processing' | 'interrupted' | string;
  /** Unix seconds when capacity is expected again, when known. */
  retry_at: number | null;
  expires_at: number | null;
}

export interface LlmQueueStatus {
  tickets: LlmQueueTicket[];
  generated_at: number;
}

/** The signed-in user's waiting answers (only their own). */
export const apiGetLlmQueue = async (signal?: AbortSignal): Promise<LlmQueueStatus> => {
  const resp = await authFetch(`${API_BASE_URL}/llm/queue`, { headers: { ...authHeaders() }, signal });
  if (!resp.ok) throw new Error('Could not load the queue status');
  return resp.json();
};

/** Cancel a waiting answer, or dismiss an interrupted one. */
export const apiCancelLlmQueueTicket = async (ticketId: string): Promise<void> => {
  const resp = await authFetch(`${API_BASE_URL}/llm/queue/${encodeURIComponent(ticketId)}`, {
    method: 'DELETE',
    headers: { ...authHeaders() },
  });
  if (!resp.ok) throw new Error('Could not cancel the waiting request');
};

/** How this worker holds the LLM limits (admin overview). Never contains the Redis URL. */
export interface LlmSharedState {
  required: boolean;
  redis_configured: boolean;
  redis_reachable: boolean;
  mode: 'redis' | 'refusing_new_answers' | 'per_process' | string;
  strict_failures: number;
  last_failure_at: number | null;
  last_recovered_at: number | null;
  worker_pid: number;
  workers_sharing_limits: number;
  interrupted_answers_recovered: number;
}


// ----------------------------------------------------------------------------- Token optimizer (admin)
// Every figure comes from the database. estimated_* = tokenizer counts before sending; actual_* = provider-reported.

export type TokenOptimizerMode = 'on' | 'shadow' | 'off';
export type TokenProfileName = 'SIMPLE' | 'MEDIUM' | 'COMPLEX';
export interface TokenBudgetProfile {
  total: number;
  system: number;
  summary: number;
  history: number;
  memory: number;
  rag: number;
  question: number;
  overhead: number;
  output: number;
  rag_chunks: number;
  rag_chunk_tokens: number;
}
export interface TokenOptimizerConfig {
  mode: TokenOptimizerMode;
  rollout_percent: number;
  profiles: Record<TokenProfileName, TokenBudgetProfile>;
  history_messages: number;
  rag_min_chunks: number;
  rag_max_chunks: number;
  rag_chunk_tokens: number;
  rag_min_relevance: number;
  summary_max_tokens: number;
  output_reserve_tokens: number;
  strict_total: boolean;
  context_windows: Record<string, number>;
}
export interface TokenOptimizerSummary {
  requests: number;
  applied: number;
  shadow: number;
  not_applied: Record<string, number>;
  estimated_original_tokens: number;
  estimated_optimized_tokens: number;
  estimated_sent_tokens: number;
  estimated_saved_tokens: number;
  estimated_reduction_percent: number | null;
  shadow_estimated_saveable_tokens: number;
  actual_input_tokens: number;
  actual_output_tokens: number;
  actual_cached_tokens: number;
  calls_with_actual_usage: number;
  calls_estimated_only: number;
  provider_calls: number;
  failed_calls: number;
  retries: number;
  fallback_requests: number;
  budget_violations: number;
  mandatory_overflow_requests: number;
  complexity: Record<string, number>;
  token_methods: Record<string, number>;
  optimizer_ms_avg: number | null;
  estimated_cost_saved_usd: number;
  unpriced_saving_requests: number;
  actual_cost_usd: number;
  unpriced_calls: number;
  estimate_vs_actual: { calls: number; median_ratio: number; min_ratio: number; max_ratio: number } | null;
}
export interface TokenSectionTotals {
  original: number;
  optimized: number;
  allocated: number;
  requests: number;
  saved: number;
}
export interface TokenOptimizerOverview {
  window_days: number;
  config: TokenOptimizerConfig;
  environment: TokenOptimizerConfig;
  summary: TokenOptimizerSummary;
  components: { sections: Record<string, TokenSectionTotals>; stats: Record<string, number>; cache: Record<string, number> };
  tokenizers: Record<string, string>;
  calibration: Record<string, number>;
  tokenizer_mismatches: Record<string, number>;
  process_cache: Record<string, number>;
  rows_capped: boolean;
}
export interface TokenProviderRow {
  provider: string;
  model: string;
  key_label: string | null;
  calls: number;
  successes: number;
  failures: number;
  retries: number;
  fallback_answers: number;
  actual_input_tokens: number;
  actual_output_tokens: number;
  actual_cached_tokens: number;
  estimated_only_calls: number;
  estimated_sent_tokens: number;
  estimated_saved_tokens: number;
  actual_cost_usd: number | null;
  estimated_cost_saved_usd: number | null;
}
export interface TokenUserRow {
  user_id: string | null;
  email: string | null;
  requests: number;
  applied: number;
  conversations: number;
  estimated_original_tokens: number;
  estimated_sent_tokens: number;
  estimated_saved_tokens: number;
  actual_input_tokens: number;
  actual_output_tokens: number;
}
export interface TokenRequestCall {
  provider: string;
  model: string;
  key_label: string | null;
  status: string;
  failure_category: string | null;
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number | null;
  tokens_estimated: boolean;
}
export interface TokenRequestRow {
  id: string;
  created_at: string;
  user_id: string | null;
  conversation_id: string | null;
  path: string;
  mode: string;
  applied: boolean;
  reason: string | null;
  complexity: string;
  token_method: string;
  estimated_original_tokens: number;
  estimated_optimized_tokens: number;
  estimated_sent_tokens: number;
  profile_total: number;
  effective_total: number;
  mandatory_overflow: number;
  budget_ok: boolean;
  optimizer_ms: number | null;
  calls: TokenRequestCall[];
}
export interface TokenOptimizerSettingsResponse {
  effective: TokenOptimizerConfig;
  environment: TokenOptimizerConfig;
  overrides: Partial<TokenOptimizerConfig>;
}

const tokenOptimizerRequest = async <T,>(path: string, init: RequestInit = {}, failure = 'Failed to load token optimizer data'): Promise<T> => {
  const headers: Record<string, string> = { ...authHeaders() };
  if (init.body) headers['Content-Type'] = 'application/json';
  const resp = await authFetch(`${API_BASE_URL}/admin/llm/token-optimizer${path}`, { ...init, headers });
  if (!resp.ok) {
    const errorData = await resp.json().catch(() => ({}));
    throw new Error(typeof errorData.detail === 'string' ? errorData.detail : failure);
  }
  return resp.json();
};

/** Admin only: totals, per-component savings, cache, tokenizer status and the effective configuration. */
export const apiGetTokenOptimizer = (days = 7) => tokenOptimizerRequest<TokenOptimizerOverview>(`?days=${days}`);
/** Admin only: per provider / model / API key (by label) actual usage, retries, fallbacks and savings. */
export const apiGetTokenOptimizerProviders = (days = 7) =>
  tokenOptimizerRequest<{ window_days: number; items: TokenProviderRow[] }>(`/providers?days=${days}`);
/** Admin only: per-user savings and actual usage. */
export const apiGetTokenOptimizerUsers = (days = 7) =>
  tokenOptimizerRequest<{ window_days: number; items: TokenUserRow[] }>(`/users?days=${days}`);
/** Admin only: latest requests with before/after estimates and their provider calls. */
export const apiGetTokenOptimizerRequests = (days = 7, limit = 30) =>
  tokenOptimizerRequest<{ window_days: number; items: TokenRequestRow[] }>(`/requests?days=${days}&limit=${limit}`);
export const apiGetTokenOptimizerSettings = () => tokenOptimizerRequest<TokenOptimizerSettingsResponse>('/settings');
/** Admin only: replace the stored overrides (mode, rollout, budgets, limits). Audited. */
export const apiPutTokenOptimizerSettings = (overrides: Partial<TokenOptimizerConfig>) =>
  tokenOptimizerRequest<TokenOptimizerSettingsResponse>(
    '/settings', { method: 'PUT', body: JSON.stringify(overrides) }, 'Could not save the token optimizer settings');
