import { describe, expect, test } from 'vitest';
import { CoreError } from '../control/api';
import { errorMessage } from './core';
import { de } from './de';
import { en } from './en';
import { createFormat, localeFor } from './format';
import { detectLanguage } from './index';

/** A moment in local time, in seconds as the core sends it. */
const at = (day: number, hour: number, minute = 0) => new Date(2026, 11, day, hour, minute).getTime() / 1000;

/** Every text with its path. Texts with values are filled with a marker. */
function texts(messages: object, path = ''): [string, string][] {
  return Object.entries(messages).flatMap(([key, value]: [string, unknown]) => {
    const name = `${path}${key}`;
    if (typeof value === 'string') return [[name, value]];
    if (typeof value === 'function') return [[name, String((value as (...values: unknown[]) => string)(7, 7))]];
    return texts(value as object, `${name}.`);
  });
}

test('picks the first language of the browser that Pebbo speaks, otherwise English', () => {
  expect(detectLanguage(['fr-CH', 'de-CH', 'en'])).toBe('de');
  expect(detectLanguage(['en-US', 'de'])).toBe('en');
  expect(detectLanguage(['fr', 'it'])).toBe('en');
  expect(detectLanguage([])).toBe('en');
});

test('both languages have every text with the same values', () => {
  const german = texts(de);
  const english = new Map(texts(en));
  expect([...english.keys()].sort()).toEqual(german.map(([name]) => name).sort());
  const values = (text: string) => (text.match(/\{\w+\}|7/g) ?? []).sort();
  for (const [name, text] of german) {
    // The German interface needs no note about German texts.
    if (name !== 'routines.germanNote') expect(text, name).not.toBe('');
    expect(english.get(name), name).not.toBe('');
    expect(values(english.get(name)!), name).toEqual(values(text));
  }
  // Swiss spelling
  expect(german.filter(([, text]) => text.includes('ß'))).toEqual([]);
});

describe('dates and times', () => {
  const german = createFormat('de', 'de-CH');
  const english = createFormat('en', 'en-GB');

  test('follow the language and the region of the browser', () => {
    expect(localeFor('en', ['de-CH', 'en-US'])).toBe('en-US');
    expect(localeFor('en', ['de-CH'])).toBe('en-GB');
    expect(localeFor('de', ['en-US', 'de'])).toBe('de-CH');
    expect(german.day(at(23, 12))).toBe('Mittwoch, 23. Dezember');
    expect(english.day(at(23, 12))).toMatch(/^Wednesday,? 23 December$/);
    expect(german.time(at(23, 7, 5))).toBe('07:05');
    expect(english.dateTime(at(23, 7, 5))).toContain('23/12/2026');
  });

  test('name close moments the way people do', () => {
    const now = at(23, 23, 50);
    expect(german.moment(at(24, 0, 10), now)).toBe('morgen um 00:10');
    expect(english.moment(at(23, 23, 55), now)).toBe('today at 23:55');
    expect(german.moment(at(27, 9), now)).toBe('Sonntag, 27. Dezember um 09:00');
    expect(german.ago(at(23, 23, 45), now)).toBe('vor 5 Minuten');
    expect(english.ago(at(23, 20, 50), now)).toBe('3 hours ago');
    expect(english.ago(at(22, 9), now)).toBe('yesterday');
    // A clock that runs ahead does not lead to a time in the future.
    expect(german.ago(at(24, 1), now)).toBe('in dieser Minute');
  });
});

describe('errors of the core', () => {
  test('are translated when they are known', () => {
    const error = new CoreError(409, 'Es gibt schon jemanden namens Sara.');
    expect(errorMessage('en', en, error).text).toBe('There is already someone called Sara.');
    expect(errorMessage('de', de, error).text).toBe('Es gibt schon jemanden namens Sara.');
    expect(errorMessage('de', de, new CoreError(422, 'A person needs a name.')).text).toBe('Gib einen Namen ein.');
  });

  test('are quoted when they are not', () => {
    const error = new CoreError(400, 'Etwas ganz Neues.');
    expect(errorMessage('en', en, error)).toEqual({ kind: 'generic', text: en.errors.coreSays, original: 'Etwas ganz Neues.' });
    expect(errorMessage('de', de, error)).toEqual({ kind: 'generic', text: 'Etwas ganz Neues.' });
  });

  test('say what kind of problem it is', () => {
    const kind = (error: unknown) => errorMessage('en', en, error);
    expect(kind(new TypeError('Failed to fetch'))).toEqual({ kind: 'unreachable', text: en.errors.unreachable });
    expect(kind(new CoreError(502))).toEqual({ kind: 'unreachable', text: en.errors.unreachable });
    expect(kind(new CoreError(403))).toEqual({ kind: 'forbidden', text: en.errors.forbidden });
    expect(kind(new CoreError(404, 'Not Found'))).toEqual({ kind: 'missing', text: en.errors.missing });
    expect(kind(new CoreError(422))).toEqual({ kind: 'generic', text: en.errors.invalid });
    expect(kind(new CoreError(500, 'Internal Server Error'))).toEqual({ kind: 'generic', text: en.errors.server });
  });
});
