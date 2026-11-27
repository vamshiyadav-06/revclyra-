import { useState } from 'react';
import { usePasswordReveal } from '../ui/PasswordReveal';
import { expiredSessionError } from './sessionExpired';

export function useSignInForm(search: URLSearchParams) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [unlockKey, setUnlockKey] = useState('');
  const [unlockRequired, setUnlockRequired] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(() => expiredSessionError(search));
  const reveal = usePasswordReveal();

  return { email, setEmail, password, setPassword, unlockKey, setUnlockKey, unlockRequired,
    setUnlockRequired, loading, setLoading, error, setError, reveal };
}
