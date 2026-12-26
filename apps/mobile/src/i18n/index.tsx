import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react';
import { useLocales } from 'expo-localization';
import type { ValueStore } from '../storage';
import { de, type Strings } from './de';
import { en } from './en';
import {
  formatDay,
  formatDue,
  formattingLocale,
  isLanguagePreference,
  resolveLanguage,
  type Language,
  type LanguagePreference,
} from './language';

const STRINGS: Record<Language, Strings> = { de, en };

interface Localisation {
  language: Language;
  preference: LanguagePreference;
  setPreference(preference: LanguagePreference): void;
  strings: Strings;
  /** A reminder's time in the current language. */
  due(dueAt: number): string;
  /** A day without a time, such as 2027-01-15. */
  day(day: string): string;
}

const LocalisationContext = createContext<Localisation | undefined>(undefined);

/** Follows the phone's language, also while the app is open, unless the person chose one. */
export function LanguageProvider({ store, children }: { store: ValueStore; children: ReactNode }) {
  const phone = useLocales();
  // undefined until the stored choice is known, so the app never flashes in the wrong language.
  const [preference, setPreference] = useState<LanguagePreference>();

  useEffect(() => {
    store.load().then(
      (stored) => setPreference(isLanguagePreference(stored) ? stored : 'system'),
      () => setPreference('system'),
    );
  }, [store]);

  const choose = useCallback(
    (chosen: LanguagePreference) => {
      setPreference(chosen);
      // If the choice cannot be stored, it still holds until the app closes.
      store.save(chosen).catch(() => undefined);
    },
    [store],
  );

  const value = useMemo<Localisation | undefined>(() => {
    if (!preference) return undefined;
    const language = resolveLanguage(preference, phone);
    const strings = STRINGS[language];
    const locale = formattingLocale(language, phone);
    return {
      language,
      preference,
      setPreference: choose,
      strings,
      due: (dueAt) => formatDue(dueAt, locale, strings.time),
      day: (day) => formatDay(day, locale),
    };
  }, [preference, phone, choose]);

  return value ? <LocalisationContext.Provider value={value}>{children}</LocalisationContext.Provider> : null;
}

export function useLocalisation(): Localisation {
  const value = useContext(LocalisationContext);
  if (!value) throw new Error('useLocalisation needs a LanguageProvider.');
  return value;
}

export function useStrings(): Strings {
  return useLocalisation().strings;
}

/** The current texts for effects and callbacks that must not run again when the language changes. */
export function useLatestStrings(): RefObject<Strings> {
  const strings = useStrings();
  const latest = useRef(strings);
  latest.current = strings;
  return latest;
}
