import { useState } from 'react';

/** Show/hide state for one password field: each field gets its own eye. */
export function usePasswordReveal() {
  const [visible, setVisible] = useState(false);
  return {
    visible,
    type: visible ? 'text' : 'password',
    toggle: () => setVisible((v) => !v),
    hide: () => setVisible(false),
  } as const;
}
