import { useId } from 'react';
import { LANGUAGES, setLanguage, useI18n, type Language } from './i18n';

/** Each language is written in itself, so everyone finds theirs. */
const NAMES: Record<Language, string> = { de: 'Deutsch', en: 'English' };

export function LanguageSwitch() {
  const { language, t } = useI18n();
  const name = useId();
  return (
    <fieldset className="switcher">
      <legend className="visually-hidden">{t.language.label}</legend>
      {LANGUAGES.map((option) => (
        <label key={option} lang={option}>
          <input type="radio" name={name} value={option} checked={language === option} onChange={() => setLanguage(option)} />
          {NAMES[option]}
        </label>
      ))}
    </fieldset>
  );
}
