import type { Language } from './index';

/** Swiss German and British English are Pebbo's defaults; the browser's own region wins. */
const DEFAULT_LOCALES: Record<Language, string> = { de: 'de-CH', en: 'en-GB' };

export function localeFor(language: Language, preferred: readonly string[] = navigator.languages ?? []): string {
  return preferred.find((tag) => tag.toLowerCase().startsWith(`${language}-`)) ?? DEFAULT_LOCALES[language];
}

export interface Format {
  locale: string;
  /** "2026-12-23", as a date field wants it. */
  date(seconds: number): string;
  /** "Mittwoch, 23. Dezember" */
  day(seconds: number): string;
  /** "Montag und Samstag", with Monday as 0. */
  weekdays(days: readonly number[]): string;
  /** "07:30" */
  time(seconds: number): string;
  /** "23.12.26, 07:30" */
  dateTime(seconds: number): string;
  /** "morgen um 07:30", "Freitag, 25. Dezember um 07:30" */
  moment(seconds: number, now?: number): string;
  /** "vor 5 Minuten", "gestern" */
  ago(seconds: number, now?: number): string;
}

const DAY = 86_400;

/** Days and times in one time zone: the given one, otherwise that of the browser. */
export function createFormat(language: Language, locale = localeFor(language), timeZone?: string): Format {
  const day = new Intl.DateTimeFormat(locale, { timeZone, weekday: 'long', day: 'numeric', month: 'long' });
  const weekday = new Intl.DateTimeFormat(locale, { timeZone: 'UTC', weekday: 'long' });
  const list = new Intl.ListFormat(locale);
  const time = new Intl.DateTimeFormat(locale, { timeZone, hour: '2-digit', minute: '2-digit' });
  const dateTime = new Intl.DateTimeFormat(locale, { timeZone, dateStyle: 'short', timeStyle: 'short' });
  const digits = new Intl.DateTimeFormat('en-US', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' });
  const date = (seconds: number) => {
    const parts = Object.fromEntries(digits.formatToParts(seconds * 1000).map(({ type, value }) => [type, value]));
    return `${parts.year}-${parts.month}-${parts.day}`;
  };
  /** Whole calendar days between two moments, so 23:50 to 00:10 is one day. */
  const dayDistance = (seconds: number, now: number) => (Date.parse(date(seconds)) - Date.parse(date(now))) / 1000 / DAY;
  const relative = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
  const at = language === 'de' ? 'um' : 'at';
  const current = () => Date.now() / 1000;
  return {
    locale,
    date,
    day: (seconds) => day.format(seconds * 1000),
    // 1 January 2024 was a Monday.
    weekdays: (days) => list.format(days.map((index) => weekday.format(Date.UTC(2024, 0, 1 + index)))),
    time: (seconds) => time.format(seconds * 1000),
    dateTime: (seconds) => dateTime.format(seconds * 1000),
    moment(seconds, now = current()) {
      const distance = dayDistance(seconds, now);
      const name = distance === 0 || distance === 1 ? relative.format(distance, 'day') : day.format(seconds * 1000);
      return `${name} ${at} ${time.format(seconds * 1000)}`;
    },
    ago(seconds, now = current()) {
      const past = Math.max(0, now - seconds);
      if (past < 3600) return relative.format(-Math.round(past / 60), 'minute');
      if (past < DAY / 2) return relative.format(-Math.round(past / 3600), 'hour');
      const distance = dayDistance(seconds, now);
      return distance > -7 ? relative.format(distance, 'day') : day.format(seconds * 1000);
    },
  };
}
