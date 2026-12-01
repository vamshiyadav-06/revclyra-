import { useId, useRef, useState, type FormEvent } from 'react';
import { Loader2, Trash2, TriangleAlert, X } from 'lucide-react';
import { BRAND_NAME } from '../../brand';
import { SettingsSection } from './SettingsSection';

export function DeleteAccountSetting({ onDelete }: { onDelete: (password: string) => Promise<void> }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const cancelButton = useRef<HTMLButtonElement>(null);
  const submitting = useRef(false);
  const titleId = useId();
  const descriptionId = useId();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const open = () => {
    setError('');
    dialog.current?.showModal();
    cancelButton.current?.focus();
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting.current) return;
    const password = new FormData(event.currentTarget).get('current-password');
    if (typeof password !== 'string' || !password) return;
    submitting.current = true;
    setBusy(true);
    setError('');
    try {
      await onDelete(password);
      dialog.current?.close();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not delete your account. Please try again.');
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  };

  return (
    <SettingsSection title="Delete account" description="Permanently delete your account and personal data." icon={Trash2} className="settings-danger">
      <button type="button" className="settings-button settings-button-danger" onClick={open}>Delete account</button>
      <dialog
        ref={dialog}
        className="settings-dialog"
        aria-labelledby={titleId}
        aria-describedby={descriptionId}
        onCancel={(event) => { if (submitting.current) event.preventDefault(); }}
        onClose={() => dialog.current?.querySelector('form')?.reset()}
      >
        <form onSubmit={handleSubmit} aria-busy={busy}>
          <div className="settings-dialog-head">
            <span className="settings-icon"><TriangleAlert size={19} aria-hidden="true" /></span>
            <button type="button" className="settings-icon-button" aria-label="Close" disabled={busy} onClick={() => dialog.current?.close()}>
              <X size={19} aria-hidden="true" />
            </button>
          </div>
          <h2 id={titleId}>Delete your account?</h2>
          <p id={descriptionId}>
            Are you sure you want to permanently delete your {BRAND_NAME} account? Your personal conversations, saved memories and account preferences will be deleted, subject to applicable retention requirements. This action cannot be undone.
          </p>
          <label className="settings-field">
            <span>Confirm your current password</span>
            <input type="password" name="current-password" autoComplete="current-password" maxLength={72} required disabled={busy} />
          </label>
          {error && <p className="settings-error" role="alert">{error}</p>}
          <div className="settings-dialog-actions">
            <button ref={cancelButton} type="button" className="settings-button" disabled={busy} onClick={() => dialog.current?.close()}>Cancel</button>
            <button type="submit" className="settings-button settings-button-confirm" disabled={busy}>
              {busy && <Loader2 className="animate-spin" size={15} aria-hidden="true" />}
              {busy ? 'Deleting account…' : 'Delete account'}
            </button>
          </div>
        </form>
      </dialog>
    </SettingsSection>
  );
}
