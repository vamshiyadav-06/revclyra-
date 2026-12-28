/** Test fixture: a generated document as the API returns it (tests only). */
import type { GeneratedDocument } from '../../types';

const A = 'a'.repeat(32);

export const makeDoc = (overrides: Partial<GeneratedDocument> & { status?: GeneratedDocument['preview']['status'] } = {}): GeneratedDocument => {
  const { status = 'ready', ...rest } = overrides;
  return {
    id: A, chat_id: 'chat-1', message_id: 'm1', filename: 'SAP_BRIM_RFP.docx', format: 'docx', size_bytes: 1000,
    available: true, created_at: '2026-12-22T10:00:00Z',
    preview: { status, page_count: status === 'ready' ? 12 : null, error: status === 'failed' ? 'The preview could not be created.' : null, can_retry: status === 'failed' },
    ...rest,
  };
};
