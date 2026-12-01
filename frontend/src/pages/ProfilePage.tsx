import React from 'react';
import { CalendarDays, Mail, ShieldCheck, UserRound, type LucideIcon } from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import './profile-page.css';

function ProfileField({ icon: Icon, label, value }: { icon: LucideIcon; label: string; value: string }) {
  return (
    <div className="profile-detail">
      <dt><Icon size={16} aria-hidden="true" /> {label}</dt>
      <dd>{value}</dd>
    </div>
  );
}

export const ProfilePage: React.FC = () => {
  const { user } = useAuth();

  return (
    <section className="workspace-page profile-page">
      <header className="workspace-heading">
        <h1><UserRound className="profile-heading-icon" size={24} aria-hidden="true" /> Profile</h1>
        <p>Your personal details and workspace account information.</p>
      </header>

      <div className="profile-panel">
        <div className="profile-identity">
          <span className="profile-identity-avatar" aria-hidden="true">
            {user?.avatar ? (
              <img src={user.avatar} alt="" />
            ) : (
              user?.name?.charAt(0).toUpperCase() || <UserRound size={16} />
            )}
          </span>
          <div className="profile-identity-text">
            <strong>{user?.name || 'Not provided'}</strong>
            <span>{user?.email || 'Not provided'}</span>
            <span className="profile-connection">Connected enterprise profile</span>
          </div>
        </div>
        <section className="profile-section" aria-labelledby="profile-personal-heading">
          <h2 id="profile-personal-heading">
            <span className="profile-section-icon" aria-hidden="true"><UserRound size={16} /></span>
            Personal Information
          </h2>
          <dl className="profile-details">
            <ProfileField icon={UserRound} label="Full name" value={user?.name || 'Not provided'} />
            <ProfileField icon={Mail} label="Email address" value={user?.email || 'Not provided'} />
            {user?.dateOfBirth && <ProfileField icon={CalendarDays} label="Date of birth" value={user.dateOfBirth} />}
          </dl>
        </section>

        <section className="profile-section" aria-labelledby="profile-security-heading">
          <h2 id="profile-security-heading">
            <span className="profile-section-icon" aria-hidden="true"><ShieldCheck size={16} /></span>
            Account Security
          </h2>
          <dl className="profile-security">
            <dt>Security Model</dt>
            <dd>JWT Enterprise Isolation</dd>
          </dl>
        </section>
      </div>
    </section>
  );
};
