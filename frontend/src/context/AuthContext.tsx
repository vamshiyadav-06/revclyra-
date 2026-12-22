import { createContext, useContext } from 'react';

import type { AuthTokenResponse, User } from '../types';

// The session context and its hook. The provider component lives in AuthProvider.tsx, so this module exports
// no component (React Fast Refresh needs component modules to export only components).
export interface AuthContextType {
  user: User | null;
  token: string | null;
  loading: boolean;
  login: (email: string, password: string, unlockKey?: string, mfaCode?: string) => Promise<void>;
  adminLogin: (email: string, password: string, unlockKey?: string, mfaCode?: string) => Promise<void>;
  /** Organisation accounts sign in through the Organisation Portal. */
  orgLogin: (email: string, password: string, unlockKey?: string, mfaCode?: string) => Promise<User>;
  /** Stores a session returned by activation or a password change (the server revoked the old token). */
  applySession: (session: AuthTokenResponse) => User;
  register: (name: string, email: string, password: string) => Promise<void>;
  updateProfile: (updates: { name: string; dateOfBirth?: string; avatar?: string }) => void;
  /** Remembers the answer language the server accepted. */
  setPreferredLanguage: (code: string) => void;
  setQuestionLanguage: (code: string | null) => void;
  logout: () => void;
  deleteAccount: (currentPassword: string) => Promise<void>;
}

export const AuthContext = createContext<AuthContextType | undefined>(undefined);

export const useAuth = (): AuthContextType => {
  const context = useContext(AuthContext);

  if (!context) {
    throw new Error(
      'useAuth must be used within an AuthProvider'
    );
  }

  return context;
};
