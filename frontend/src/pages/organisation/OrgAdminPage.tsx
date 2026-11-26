import React, { useEffect, useState } from 'react';
import { Navigate, useParams } from 'react-router-dom';
import { PageMeta } from '../../components/ui/PageMeta';
import { OrgMembersPanel } from '../../components/organisation/OrgMembersPanel';
import { OrgActivityPanel } from '../../components/organisation/OrgActivityPanel';
import { OrgSettingsPanel } from '../../components/organisation/OrgSettingsPanel';
import { ORG_ROLE_LABELS, ORG_STATUS_LABELS, initials, pluralise } from '../../components/organisation/orgFormat';
import { useAuth } from '../../context/AuthContext';
import { apiOrgGetMe } from '../../services/api';
import type { OrgMe } from '../../types';
import '../../components/organisation/organisation.css';

/** /app/organisation/admin: organisation owners and admins manage members, see activity and settings. */
export const OrgAdminPage: React.FC = () => {
  const { section } = useParams();
  if (section !== undefined && section !== 'activity' && section !== 'settings') return <Navigate to="/app" replace />;
  return <OrgAdminContent section={section ?? 'members'} />;
};

function OrgAdminContent({ section }: { section: 'members' | 'activity' | 'settings' }) {
  const { user } = useAuth();
  const [me, setMe] = useState<OrgMe | null>(null);
  const [nameOverride, setNameOverride] = useState<string | null>(null);
  const [contactOverride, setContactOverride] = useState<string | null>(null);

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

  const organisationName = nameOverride ?? me?.organisation.name ?? user?.organization_name ?? 'Your organisation';
  const role = me?.role ?? user?.org_role ?? undefined;

  return (
    <>
      <PageMeta title="Organisation Admin" description="Manage your organisation's members, activity and settings." />
      <div className="org-app">
        <header className="org-app-header">
          <div className="org-app-identity">
            <span className="org-app-logo" aria-hidden="true">
              {initials(organisationName)}
            </span>
            <div>
              <span className="org-app-eyebrow">Organisation admin dashboard</span>
              <h1>{organisationName}</h1>
              <div className="org-app-meta">
                {role && <span className="org-badge org-badge-brand">{ORG_ROLE_LABELS[role] ?? role}</span>}
                {me && (
                  <span className={`org-badge ${me.organisation.status === 'active' ? 'org-badge-active' : 'org-badge-warn'}`}>
                    {ORG_STATUS_LABELS[me.organisation.status] ?? me.organisation.status}
                  </span>
                )}
                {me && <span>{pluralise(me.organisation.member_count, 'member')}</span>}
              </div>
            </div>
          </div>
        </header>

        {section === 'members' && <OrgMembersPanel currentUser={user} />}
        {section === 'activity' && <OrgActivityPanel />}
        {section === 'settings' && (
          <OrgSettingsPanel
            key={me ? 'loaded' : 'loading'}
            organisationName={organisationName}
            contactEmail={contactOverride ?? me?.organisation.contact_email ?? ''}
            onSaved={({ name, contact_email }) => {
              if (name) setNameOverride(name);
              if (contact_email) setContactOverride(contact_email);
            }}
          />
        )}
      </div>
    </>
  );
}
