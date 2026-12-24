import type { Language } from './index';

/** Swiss German and British English are Pebbo's defaults; the browser's own region wins. */
const DEFAULT_LOCALES: Record<Language, string> = { de: 'de-CH', en: 'en-GB' };

export function localeFor(language: Language, preferred: readonly string[] = navigator.languages ?? []): string {
  return preferred.find((tag) => tag.toLowerCase().startsWith(`${language}-`)) ?? DEFAULT_LOCALES[language];
}

export interface Format {
  locale: string;
  /** "Mittwoch, 23. Dezember" */
  day(seconds: number): string;
  /** "07:30" */
  time(seconds: number): string;
  /** "07:30:05", to tell two moments of one minute apart */
  timeExact(seconds: number): string;
  /** "23.12.26, 07:30" */
  dateTime(seconds: number): string;
  /** "morgen um 07:30", "Freitag, 25. Dezember um 07:30" */
  moment(seconds: number, now?: number): string;
  /** "vor 5 Minuten", "gestern" */
  ago(seconds: number, now?: number): string;
}

const DAY = 86_400;

/** Whole calendar days between two moments, so 23:50 to 00:10 is one day. */
function dayDistance(seconds: number, now: number): number {
  const start = (value: number) => {
    const date = new Date(value * 1000);
    return Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / 1000;
  };
  return Math.round((start(seconds) - start(now)) / DAY);
}

export function createFormat(language: Language, locale = localeFor(language)): Format {
  const day = new Intl.DateTimeFormat(locale, { weekday: 'long', day: 'numeric', month: 'long' });
  const time = new Intl.DateTimeFormat(locale, { hour: '2-digit', minute: '2-digit' });
  const timeExact = new Intl.DateTimeFormat(locale, { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  const dateTime = new Intl.DateTimeFormat(locale, { dateStyle: 'short', timeStyle: 'short' });
  const relative = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
  const at = language === 'de' ? 'um' : 'at';
  const current = () => Date.now() / 1000;
  return {
    locale,
    day: (seconds) => day.format(seconds * 1000),
    time: (seconds) => time.format(seconds * 1000),
    timeExact: (seconds) => timeExact.format(seconds * 1000),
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
