import React, { useState } from 'react';
import { SettingsSection } from '../ui/SettingsSection';
import { Languages } from 'lucide-react';
import { apiSetLanguage, apiSetQuestionLanguage } from '../../services/api';
import { ANSWER_LANGUAGES } from './answerLanguages';

interface LanguageCardProps {
  value: string;
  onChanged: (code: string) => void;
  /** Language questions are asked in; '' means the same as the answer language. */
  questionValue?: string;
  onQuestionChanged?: (code: string | null) => void;
}

const optionLabel = ({ english, native }: { english: string; native: string }) =>
  native === english ? english : `${native} (${english})`;

/** Settings: the language answers are written in and the language questions are asked in. */
export const LanguageCard: React.FC<LanguageCardProps> = ({ value, onChanged, questionValue = '', onQuestionChanged }) => {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const changeQuestion = async (code: string) => {
    setBusy(true);
    setError(null);
    try {
      const user = await apiSetQuestionLanguage(code || null);
      onQuestionChanged?.(user.question_language ?? null);
    } catch {
      setError('Could not change the language. Please try again.');
    } finally {
      setBusy(false);
    }
  };

  const change = async (code: string) => {
    setBusy(true);
    setError(null);
    try {
      const user = await apiSetLanguage(code);
      onChanged(user.preferred_language ?? code);
    } catch {
      setError('Could not change the language. Please try again.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <SettingsSection
      title="Language preferences"
      description="Choose the language you ask in and the language answers are written in. SAP terms such as transaction codes and table names stay as they are."
      icon={Languages}
    >
      <div className="settings-fields">
        <div className="settings-field">
          <label htmlFor="question-language">Question language</label>
          <select
            id="question-language"
            value={questionValue}
            disabled={busy}
            onChange={(e) => changeQuestion(e.target.value)}
          >
            <option value="">Same as answer language</option>
            {ANSWER_LANGUAGES.map((lang) => (
              <option key={lang.code} value={lang.code}>{optionLabel(lang)}</option>
            ))}
          </select>
        </div>
        <div className="settings-field">
          <label htmlFor="answer-language">Answer language</label>
          <select
            id="answer-language"
            value={value}
            disabled={busy}
            onChange={(e) => change(e.target.value)}
          >
            {ANSWER_LANGUAGES.map((lang) => (
              <option key={lang.code} value={lang.code}>{optionLabel(lang)}</option>
            ))}
          </select>
        </div>
      </div>
      {error && <p className="settings-error" role="alert">{error}</p>}
    </SettingsSection>
  );
};
