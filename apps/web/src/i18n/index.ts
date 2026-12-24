import { useEffect, useMemo } from 'react';
import { usePreference, writePreference } from '../preferences';
import { de, type Messages } from './de';
import { en } from './en';
import { createFormat, type Format } from './format';

export type { Messages } from './de';
export type { Format } from './format';
export { errorMessage, translateFromCore, type ErrorMessage } from './core';

export const LANGUAGES = ['de', 'en'] as const;
export type Language = (typeof LANGUAGES)[number];

export const MESSAGES: Record<Language, Messages> = { de, en };

const isLanguage = (value: string | null): value is Language => value === 'de' || value === 'en';

/** The first supported language the browser asks for, otherwise English. */
export function detectLanguage(preferred: readonly string[] = navigator.languages ?? []): Language {
  for (const tag of preferred) {
    const language = tag.slice(0, 2).toLowerCase();
    if (isLanguage(language)) return language;
  }
  return 'en';
}

export function setLanguage(language: Language): void {
  writePreference('language', language);
}

export interface I18n {
  language: Language;
  t: Messages;
  format: Format;
}

/** The texts and formats of the chosen language. The choice is kept in this browser. */
export function useI18n(): I18n {
  const stored = usePreference('language');
  const language = isLanguage(stored) ? stored : detectLanguage();
  return useMemo(() => ({ language, t: MESSAGES[language], format: createFormat(language) }), [language]);
}

/** Tells the browser and screen readers which language the page speaks and what it shows. */
export function useDocumentLanguage(title: string): void {
  const { language } = useI18n();
  useEffect(() => {
    document.documentElement.lang = language;
    document.title = title;
  }, [language, title]);
}
