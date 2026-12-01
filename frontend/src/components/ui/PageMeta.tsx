import { useEffect } from 'react';
import { BRAND_NAME } from '../../brand';

export function PageMeta({ title, description }: { title: string; description: string }) {
  useEffect(() => {
    document.title = `${title} — ${BRAND_NAME}`;
    const meta = document.querySelector('meta[name="description"]');
    meta?.setAttribute('content', description);
  }, [description, title]);
  return null;
}
