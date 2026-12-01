import React, { useEffect, useState } from 'react';
import { Brain, Trash2 } from 'lucide-react';
import { SettingsSection } from '../ui/SettingsSection';
import { apiDeleteAllMemories, apiDeleteMemory, apiListMemories, type SavedMemory } from '../../services/api';

/** Settings: what the user asked the assistant to remember ("save it"). Used in all of their chats. */
export const SavedMemoryCard: React.FC = () => {
  const [items, setItems] = useState<SavedMemory[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    apiListMemories()
      .then((list) => !cancelled && setItems(list))
      .catch(() => !cancelled && setError('Your saved memory is not available right now.'));
    return () => {
      cancelled = true;
    };
  }, []);

  const remove = async (id: string) => {
    try {
      await apiDeleteMemory(id);
      setItems((prev) => (prev ?? []).filter((m) => m.id !== id));
    } catch {
      setError('Could not delete this item.');
    }
  };

  const clearAll = async () => {
    if (!window.confirm('Delete everything the assistant has saved about you?')) return;
    try {
      await apiDeleteAllMemories();
      setItems([]);
    } catch {
      setError('Could not delete your saved memory.');
    }
  };

  return (
    <SettingsSection
      title="Saved memory"
      description="Say “save it” or “remember that …” in any chat. Saved items are used to answer you in all of your chats, and only you can see them."
      icon={Brain}
    >
      {error && <p className="settings-error" role="alert">{error}</p>}
      {items && items.length === 0 && !error && (
        <div className="settings-metric">
          <strong>Nothing saved yet</strong>
          <span>Try: “Remember that I work on SAP BRIM billing.”</span>
        </div>
      )}
      {!!items?.length && (
        <ul className="settings-memory-list">
          {items.map((item) => (
            <li key={item.id}>
              <span>{item.content}</span>
              <button type="button" className="settings-icon-button settings-button-danger" aria-label="Delete saved item" title="Delete" onClick={() => remove(item.id)}>
                <Trash2 size={15} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}
      {items && items.length > 1 && (
        <button type="button" className="settings-button settings-button-danger" onClick={clearAll}>
          Delete all saved memory
        </button>
      )}
    </SettingsSection>
  );
};
