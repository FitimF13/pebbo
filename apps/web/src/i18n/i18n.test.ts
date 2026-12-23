import { describe, expect, test } from 'vitest';
import { CoreError, NotDelivered } from '../control/api';
import { errorMessage } from './core';
import { de } from './de';
import { en } from './en';
import { createFormat, localeFor } from './format';
import { detectLanguage, type Messages } from './index';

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

/**
 * What screen readers say on their own while the microphone may be on: notices, questions, errors
 * and the state. The core wakes up on its name among the first words, see core/src/pebbo/voice/wake.py.
 */
function readOut({ face, common, errors, claims, people, memories, reminders, ...rest }: Messages): [string, string][] {
  const { routines, calendar, devices, phones, integrations, compute, instances } = rest;
  return texts({
    announce: face.announce,
    common: { ...common, actionOn: '' },
    errors,
    claims: { ...claims },
    people: { ...people, list: '', hint: '' },
    memories: { stored: memories.stored, deleted: memories.deleted, question: memories.deleteQuestion, also: memories.withdrawsSummaries },
    reminders: { question: reminders.deleteQuestion },
    routines: {
      approved: routines.approved,
      paused: routines.paused,
      resumed: routines.resumed,
      tested: routines.tested,
      question: routines.deleteQuestion,
    },
    calendar: { ...calendar, hint: '' },
    devices: { renamed: devices.renamed, paired: devices.paired, waiting: devices.waiting, question: devices.removeQuestion },
    phones: { unpaired: phones.unpaired, over: phones.codeOver, question: phones.unpairQuestion, code: phones.codeFor },
    integrations: {
      added: integrations.added,
      addedOnly: integrations.addedOnly,
      nowConnected: integrations.nowConnected,
      stillNotConnected: integrations.stillNotConnected,
      question: integrations.removeQuestion,
    },
    compute: { added: compute.added, movedUp: compute.movedUp, question: compute.removeQuestion },
    instances: { ...instances, empty: '', list: '' },
  });
}

test.each([
  ['de', de],
  ['en', en],
])('what is read out by itself in %s does not wake Pebbo', (_, messages) => {
  const spoken = readOut(messages);
  expect(spoken.length).toBeGreaterThan(100);
  const firstWords = (text: string) => text.toLowerCase().match(/[a-zäöü]+/g)?.slice(0, 4) ?? [];
  // The name, what speech recognition makes of it, and English words that sound like it.
  const names = /^(p|b)(e|a)(b|p)+(o|u|le|les|el)s?$|^people$/;
  for (const [name, text] of spoken) {
    expect(text, name).not.toMatch(/pebbo/i);
    expect(firstWords(text).filter((word) => names.test(word)), name).toEqual([]);
  }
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

  test('say who did not confirm a handoff', () => {
    expect(errorMessage('en', en, new NotDelivered('Office'))).toEqual({
      kind: 'generic',
      text: 'Office did not confirm the handoff. It cannot be sent again. Ask whether it arrived before you prepare a new one.',
    });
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
