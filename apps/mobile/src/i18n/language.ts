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

/** A day without a time, as the core writes it (2027-01-15): "Fri, 15 January 2027". */
export function formatDay(day: string, locale: string): string {
  const date = new Date(`${day}T00:00:00Z`);
  return new Intl.DateTimeFormat(locale, { weekday: 'short', day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' }).format(date);
}

/** A day the way a person of this language types it. `readDay` reads both ways. */
export function typedDay(day: string | null, language: Language): string {
  return day === null || language === 'en' ? (day ?? '') : day.split('-').reverse().join('.');
}

/** The day someone typed as 15.1.2027 or 2027-01-15, `null` for none, or `undefined` if it is no day. */
export function readDay(typed: string): string | null | undefined {
  if (!typed.trim()) return null;
  const [, d, m, y] = /^(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})$/.exec(typed.trim()) ?? [];
  const day = y ? `${y}-${m!.padStart(2, '0')}-${d!.padStart(2, '0')}` : typed.trim();
  if (!/^[1-9]\d{3}-\d{2}-\d{2}$/.test(day)) return undefined;
  const date = new Date(`${day}T00:00:00Z`);
  // JavaScript turns 31 February into a day in March.
  return Number.isNaN(date.getTime()) || date.toISOString().slice(0, 10) !== day ? undefined : day;
}
