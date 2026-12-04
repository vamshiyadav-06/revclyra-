import React, { useEffect, useState } from 'react';
import { LogOut, Monitor, Moon, Sun, UserRound } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { signOutPathFor } from '../layouts/accountRouting';
import { TokenSavingsCard, type TokenSavingsState } from '../components/chat/TokenSavingsCard';
import { SavedMemoryCard } from '../components/chat/SavedMemoryCard';
import { LanguageCard } from '../components/chat/LanguageCard';
import { apiGetTokenSavings } from '../services/api';
import { useAppearance } from '../hooks/useAppearance';
import { SettingsSection } from '../components/ui/SettingsSection';
import { DeleteAccountSetting } from '../components/ui/DeleteAccountSetting';
import './settings-page.css';
import { AuthenticatorSetting } from '../components/auth/AuthenticatorSetting';


interface SettingsPageProps {
  /** Where Sign out goes. Defaults to the account's own sign-in page; the Super Admin portal passes '/admin/login'. */
  signOutPath?: string;
}

export const SettingsPage: React.FC<SettingsPageProps> = ({ signOutPath }) => {
  const { user, logout, deleteAccount, setPreferredLanguage, setQuestionLanguage } = useAuth();
  const navigate = useNavigate();
  const [savings, setSavings] = useState<TokenSavingsState>({ status: 'loading' });

  useEffect(() => {
    let active = true;
    apiGetTokenSavings()
      .then((summary) => active && setSavings({ status: 'ready', summary }))
      .catch(() => active && setSavings({ status: 'error' }));
    return () => {
      active = false;
    };
  }, []);

  const [appearance, chooseAppearance] = useAppearance();

  const handleLogout = () => {
    // Decided before logout() clears the user: organisation members return to the organisation sign-in.
    const signIn = signOutPath ?? signOutPathFor(user);
    logout();
    navigate(signIn, { replace: true });
  };

  const handleDeleteAccount = async (password: string) => {
    const signIn = signOutPath ?? (user?.is_admin ? '/admin/login' : signOutPathFor(user));
    await deleteAccount(password);
    navigate(signIn, { replace: true });
  };

  const role = user?.is_admin ? 'Super Admin' : user?.account_type === 'organisation'
    ? (user.org_role === 'owner' ? 'Organisation Owner' : user.org_role === 'admin' ? 'Organisation Admin' : 'Organisation User')
    : 'Individual User';

  return (
    <section className="workspace-page settings-page">
      <div className="workspace-heading">
        <div>
          <h1>Settings</h1>
          <p>Manage your account and workspace preferences.</p>
        </div>
      </div>

      <SettingsSection title="Account" description="Your sign-in and account details." icon={UserRound}>
        <div className="settings-account">
          <span className="settings-avatar" aria-hidden="true">
            {user?.avatar ? <img src={user.avatar} alt="" /> : user?.name?.charAt(0).toUpperCase() || <UserRound size={18} />}
          </span>
          <div className="settings-account-identity">
            <strong>{user?.name}</strong>
            <span>{user?.email}</span>
          </div>
          <div className="settings-account-badges">
            <span className="settings-badge">{role}</span>
            <span className={`settings-badge${user?.is_active === false ? '' : ' settings-badge-active'}`}>
              {user?.is_active === false ? 'Inactive' : 'Active'}
            </span>
          </div>
        </div>
      </SettingsSection>

      <AuthenticatorSetting />

      <LanguageCard
        value={user?.preferred_language ?? 'en'}
        onChanged={setPreferredLanguage}
        questionValue={user?.question_language ?? ''}
        onQuestionChanged={setQuestionLanguage}
      />

      <TokenSavingsCard state={savings} />

      <SavedMemoryCard />

      <SettingsSection title="Appearance" description="Choose your preferred interface theme." icon={Sun}>
        <div className="appearance-options" role="group" aria-label="Interface theme">
          {([
            ['light', Sun, 'Light'],
            ['dark', Moon, 'Dark'],
            ['system', Monitor, 'System'],
          ] as const).map(([value, Icon, title]) => (
            <button
              key={value}
              type="button"
              className={`appearance-option cursor-pointer ${appearance === value ? 'selected' : ''}`}
              aria-pressed={appearance === value}
              onClick={() => chooseAppearance(value)}
            >
              <Icon size={17} aria-hidden="true" />
              <span>{title}</span>
              {appearance === value && <i />}
            </button>
          ))}
        </div>
      </SettingsSection>

      <SettingsSection title="Sign out" description="Log out of your current session on this device." icon={LogOut} className="settings-action">
        <button type="button" className="settings-button" onClick={handleLogout}>Sign out</button>
      </SettingsSection>
      <DeleteAccountSetting onDelete={handleDeleteAccount} />
    </section>
  );
};
