import React from 'react';

interface AdminCardHeaderProps {
  title: React.ReactNode;
  titleId?: string;
  description?: React.ReactNode;
  actions?: React.ReactNode;
}

/** Page title row used by every Super Admin page: heading, one-line description, actions on the right. */
export function AdminCardHeader({ title, titleId, description, actions }: AdminCardHeaderProps) {
  return (
    <div className="adm-card-head">
      <div className="adm-card-titles">
        <h2 id={titleId}>{title}</h2>
        {description && <p>{description}</p>}
      </div>
      {actions && <div className="adm-card-actions">{actions}</div>}
    </div>
  );
}
