import { useEffect, useState } from 'react';
import { apiOrgGetMe } from '../services/api';
import type { OrgMe } from '../types';

/** The signed-in member's organisation profile (`/org/me`); null until it loads or when it cannot be loaded. */
export function useOrgMe(): OrgMe | null {
  const [me, setMe] = useState<OrgMe | null>(null);

  useEffect(() => {
    let cancelled = false;
    apiOrgGetMe()
      .then((data) => {
        if (!cancelled) setMe(data);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, []);

  return me;
}
