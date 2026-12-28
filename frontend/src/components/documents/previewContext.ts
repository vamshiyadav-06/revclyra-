import { createContext, useContext } from 'react';
import type { GeneratedDocument } from '../../types';

/** Lets a document card inside an answer open the preview panel; absent outside the chat page. */
export interface DocumentPreviewContextValue {
  documents: Record<string, GeneratedDocument>;
  openId: string | null;
  openPreview: (fileId: string) => void;
}

export const DocumentPreviewContext = createContext<DocumentPreviewContextValue | null>(null);

export const useDocumentPreview = (): DocumentPreviewContextValue | null => useContext(DocumentPreviewContext);
