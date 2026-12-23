/** Which language the app speaks, and how it writes times. */
import type { Strings } from './de';

export type Language = 'de' | 'en';

/** What the person chose in the settings. `system` follows the phone. */
export type LanguagePreference = 'system' | Language;

export const LANGUAGE_PREFERENCES: LanguagePreference[] = ['system', 'de', 'en'];

export function isLanguagePreference(value: unknown): value is LanguagePreference {
  return LANGUAGE_PREFERENCES.includes(value as LanguagePreference);
}

/** The languages of the phone, most preferred first, as expo-localization reports them. */
export interface PhoneLocale {
  languageTag: string;
  languageCode: string | null;
}

// Swiss German and Low German speakers read German.
const LANGUAGES: Record<string, Language> = { de: 'de', gsw: 'de', nds: 'de', en: 'en' };

/** The language to show. English if the phone speaks neither German nor English. */
export function resolveLanguage(preference: LanguagePreference, phone: PhoneLocale[]): Language {
  if (preference !== 'system') return preference;
  for (const { languageCode } of phone) {
    const language = languageCode ? LANGUAGES[languageCode] : undefined;
    if (language) return language;
  }
  return 'en';
}

/** The locale for dates and times: the phone's own region if it fits, such as en-GB or de-CH. */
export function formattingLocale(language: Language, phone: PhoneLocale[]): string {
  return phone.find((locale) => locale.languageCode === language)?.languageTag ?? language;
}

const DAY_MS = 86_400_000;

function dayNumber(date: Date): number {
  return Math.round(Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / DAY_MS);
}

/** When a reminder is due, in the phone's time zone: "Today, 08:00" or "Thu, 7 January, 08:00". */
export function formatDue(dueAt: number, locale: string, strings: Strings['time'], now = new Date()): string {
  const due = new Date(dueAt * 1000);
  const time = new Intl.DateTimeFormat(locale, { hour: '2-digit', minute: '2-digit' }).format(due);
  switch (dayNumber(due) - dayNumber(now)) {
    case 0:
      return strings.today(time);
    case 1:
      return strings.tomorrow(time);
    case -1:
      return strings.yesterday(time);
    default: {
      const year = due.getFullYear() === now.getFullYear() ? {} : { year: 'numeric' as const };
      const day = new Intl.DateTimeFormat(locale, { weekday: 'short', day: 'numeric', month: 'long', ...year }).format(due);
      return strings.other(day, time);
    }
  }
}
