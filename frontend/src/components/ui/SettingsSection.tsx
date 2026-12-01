import { useId, type ReactNode } from 'react';
import type { LucideIcon } from 'lucide-react';

export function SettingsSection({ title, description, icon: Icon, children, className = '' }: {
  title: string;
  description?: string;
  icon: LucideIcon;
  children: ReactNode;
  className?: string;
}) {
  const id = useId();
  return (
    <section className={`settings-group ${className}`} aria-labelledby={id}>
      <div className="settings-group-heading">
        <span className="settings-icon"><Icon size={17} aria-hidden="true" /></span>
        <div>
          <h2 id={id}>{title}</h2>
          {description && <p>{description}</p>}
        </div>
      </div>
      <div className="settings-group-content">{children}</div>
    </section>
  );
}
