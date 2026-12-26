import { describe, expect, test } from 'vitest';
import { de } from './de';
import { en } from './en';
import { formatDue, formattingLocale, isLanguagePreference, resolveLanguage, type PhoneLocale } from './language';

const phone = (...tags: string[]): PhoneLocale[] =>
  tags.map((languageTag) => ({ languageTag, languageCode: languageTag.split('-')[0] ?? null }));

describe('language', () => {
  test.each([
    [['de-CH', 'en-GB'], 'de'],
    [['en-US', 'de-DE'], 'en'],
    [['fr-CH', 'de-CH'], 'de'],
    [['gsw-CH'], 'de'],
    [['fr-FR'], 'en'],
    [[], 'en'],
  ])('a phone in %j reads %s', (tags, language) => {
    expect(resolveLanguage('system', phone(...tags))).toBe(language);
  });

  test('a chosen language wins over the phone', () => {
    expect(resolveLanguage('en', phone('de-CH'))).toBe('en');
    expect(isLanguagePreference('de')).toBe(true);
    expect(isLanguagePreference('fr')).toBe(false);
  });

  test('times follow the region of the phone if it fits the language', () => {
    expect(formattingLocale('de', phone('en-GB', 'de-CH'))).toBe('de-CH');
    expect(formattingLocale('en', phone('de-CH'))).toBe('en');
  });
});

describe('formatDue', () => {
  // Local times, as the phone's own clock shows them.
  const now = new Date(2026, 11, 30, 23, 30);
  const at = (...when: [number, number, number, number]) => new Date(...when).getTime() / 1000;

  test('names the days around today', () => {
    expect(formatDue(at(2026, 11, 30, 8), 'de-CH', de.time, now)).toBe('Heute, 08:00');
    expect(formatDue(at(2026, 11, 31, 0), 'en-GB', en.time, now)).toBe('Tomorrow, 00:00');
    expect(formatDue(at(2026, 11, 29, 20), 'en-GB', en.time, now)).toBe('Yesterday, 20:00');
  });

  test('writes other days out, with the year if it is another one', () => {
    expect(formatDue(at(2026, 11, 24, 8), 'de-CH', de.time, now)).toMatch(/^Do\.?, 24\. Dezember, 08:00$/);
    expect(formatDue(at(2027, 0, 7, 8), 'en-GB', en.time, now)).toMatch(/^Thu,? 7 January 2027, 08:00$/);
  });
});

/** Every text as one string, functions called with placeholders. */
function texts(value: unknown, path = ''): [string, string][] {
  if (typeof value === 'string') return [[path, value]];
  if (typeof value === 'function') return [[path, String((value as (...args: string[]) => string)('A', 'B', 'C'))]];
  if (Array.isArray(value)) return value.flatMap((entry, index) => texts(entry, `${path}.${index}`));
  return Object.entries(value as object).flatMap(([key, entry]) => texts(entry, path ? `${path}.${key}` : key));
}

test('both languages have a text for everything, and none was left untranslated', () => {
  const german = new Map(texts(de));
  const english = new Map(texts(en));
  expect([...english.keys()]).toEqual([...german.keys()]);
  expect([...german.values(), ...english.values()].filter((text) => !text.trim())).toEqual([]);
  const same = [...german].filter(([path, text]) => english.get(path) === text).map(([, text]) => text);
  expect(same).toMatchInlineSnapshot(`
    [
      "Chat",
      "OK",
      "A, B",
      "Pebbo A",
      "Code",
      "Routine",
      "Person",
      "Name",
      "Status",
      "Version",
      "Relay",
    ]
  `);
});
