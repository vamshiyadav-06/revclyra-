import { useState } from 'react';
import { usePasswordReveal } from '../../hooks/usePasswordReveal';
import { expiredSessionError } from './sessionExpired';

export function useSignInForm(search: URLSearchParams) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [unlockKey, setUnlockKey] = useState('');
  const [unlockRequired, setUnlockRequired] = useState(false);
  const [mfaCode, setMfaCode] = useState('');
  const [mfaRequired, setMfaRequired] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(() => expiredSessionError(search));
  const reveal = usePasswordReveal();

  return { email, setEmail, password, setPassword, unlockKey, setUnlockKey, unlockRequired,
    setUnlockRequired, mfaCode, setMfaCode, mfaRequired, setMfaRequired, loading, setLoading, error, setError, reveal };
}
