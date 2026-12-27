import { describe, expect, test } from 'vitest';
import { CoreError, NotDelivered } from '../control/api';
import { errorMessage } from './core';
import { de } from './de';
import { en } from './en';
import { createFormat, localeFor } from './format';
import { SPOKEN } from '../test/speech';
import { wakesPebbo } from '../test/wake';
import { detectLanguage, type Messages } from './index';

/** A moment in local time, in seconds as the core sends it. */
const at = (day: number, hour: number, minute = 0) => new Date(2026, 11, day, hour, minute).getTime() / 1000;

/** Every text with its path. Texts with values are filled with a marker. */
function texts(messages: object, marker: string | number = 7, path = ''): [string, string][] {
  return Object.entries(messages).flatMap(([key, value]: [string, unknown]) => {
    const name = `${path}${key}`;
    if (typeof value === 'string') return [[name, value]];
    if (typeof value === 'function') return [[name, String((value as (...values: unknown[]) => string)(marker, marker))]];
    return texts(value as object, marker, `${name}.`);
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
    expect(text, name).not.toBe('');
    expect(english.get(name), name).not.toBe('');
    expect(values(english.get(name)!), name).toEqual(values(text));
  }
  // Swiss spelling
  expect(german.filter(([, text]) => text.includes('ß'))).toEqual([]);
});

/**
 * What the page gives screen readers to say on their own while the microphone may be on: notices,
 * questions, errors, the state and whatever it puts the focus on. Every name in it is `name`. Not in
 * it: what is in entries, what the core is quoted with and what a screen reader adds beyond the kind
 * of a title, area or button.
 */
function readOut(t: Messages, spoken: { title: string; area: string; button: string }, name: string): [string, string][] {
  const { claims, people, memories, reminders, routines, calendar, devices, phones, integrations, compute, providers, instances, approvals } = t;
  const { actionOn, ...common } = t.common;
  const { syncedCount, hint: _, ...calendarTexts } = calendar;
  const { list: __, hint: ___, voiceKnown: ____, ...peopleTexts } = people;
  const areas = {
    claims: claims.label,
    bodies: devices.title,
    phones: phones.title,
    providers: providers.title,
    providerLog: providers.log,
    sources: calendar.sources,
    approvals: instances.approvals,
    handoffs: instances.handoffs,
  };
  return [
    ...Object.entries(t.control.sections).map(([id, { label }]): [string, string] => [`title.${id}`, `${label}, ${spoken.title}`]),
    ...Object.entries(areas).map(([id, label]): [string, string] => [`area.${id}`, `${label}, ${spoken.area}`]),
    // Errors name the area they come from, and so do the buttons that belong to them.
    ...[...Object.values(areas), ...Object.values(t.control.sections).map(({ label }) => label)].flatMap((label): [string, string][] => [
      [`dismiss.${label}`, `${actionOn(common.dismiss, label)}, ${spoken.button}`],
      [`retry.${label}`, `${actionOn(common.retry, label)}, ${spoken.button}`],
      ...texts(t.errors, name).map(([key, text]): [string, string] => [`error.${label}.${key}`, `${label}: ${text}`]),
    ]),
    ['calendar.synced', syncedCount(7)],
    // The field that gets the focus, with the address that is in it. A host can be called anything.
    ['integrations.address', `${integrations.newAddress}, http://${name}.local:8123/api/mcp/assist`],
    // The field for a new token gets the focus too. It is empty then.
    ['integrations.token', integrations.newToken],
    // The focus goes back to such a button after "no".
    ...[common.remove, common.delete, phones.unpair, phones.endCode, instances.disconnect].map((action): [string, string] => [
      `button.${action}`,
      `${actionOn(action, name)}, ${spoken.button}`,
    ]),
    ...texts(
      {
        announce: t.face.announce,
        common,
        errors: t.errors,
        claims,
        people: peopleTexts,
        memories: { stored: memories.stored, deleted: memories.deleted, changed: memories.changed, question: memories.deleteQuestion, also: memories.withdrawsSummaries },
        reminders: { question: reminders.deleteQuestion },
        routines: {
          approved: routines.approved,
          paused: routines.paused,
          resumed: routines.resumed,
          tested: routines.tested,
          changed: [routines.changed, routines.changedWaiting].map((text) => text(name)),
          changedMeanwhile: routines.changedMeanwhile,
          // The field that gets the focus, with the name that is in it.
          name: `${common.name}, ${name}`,
          question: routines.deleteQuestion,
        },
        calendar: calendarTexts,
        devices: { renamed: devices.renamed, paired: devices.paired, waiting: devices.waiting, replaces: devices.replaces, question: devices.removeQuestion },
        phones: { unpaired: phones.unpaired, over: phones.codeEnded, question: phones.unpairQuestion, endQuestion: phones.endCodeQuestion, code: phones.codeFor },
        integrations: {
          added: integrations.added,
          addedOnly: integrations.addedOnly,
          nowConnected: integrations.nowConnected,
          stillNotConnected: integrations.stillNotConnected,
          moved: integrations.moved,
          question: integrations.removeQuestion,
        },
        approvals: {
          // Always a number, never a name.
          waiting: [approvals.waiting(1), approvals.waiting(7)],
          waitingUnknown: approvals.waitingUnknown,
          results: approvals.results,
          invalid: approvals.invalid,
          details: approvals.details(approvals.name(7, '07:30')),
          // Notices and errors about one request begin with its number.
          named: [...Object.values(approvals.results), ...Object.values(approvals.invalid)].map((text) => `${approvals.name(7, '07:30')}: ${text}`),
          problems: [approvals.unclear, approvals.vanished, approvals.gone].map((text) => `${approvals.name(7, '07:30')}: ${text}`),
          // On the page as a status, or on the buttons of the request.
          status: [approvals.once, approvals.sending, approvals.timeUp, approvals.outdated, approvals.denyOnly, approvals.noRight, approvals.gone, approvals.stillOpen, approvals.notTaken],
          buttons: [approvals.approve, approvals.deny, approvals.renew, approvals.close],
        },
        compute: { added: compute.added, movedUp: compute.movedUp, addressSaved: compute.addressSaved, question: compute.removeQuestion },
        providers: {
          turnedOn: providers.turnedOn,
          turnedOff: providers.turnedOff,
          byItselfOn: providers.byItselfOn,
          byItselfOff: providers.byItselfOff,
          withdrawn: providers.withdrawn,
          question: providers.removeQuestion,
          added: providers.added,
          previewReady: providers.previewReady,
          agreed: providers.agreed,
        },
        instances: { ...instances, empty: '', list: '' },
      },
      name,
    ),
  ];
}

/** What names a body or another instance. Both are called "Pebbo" until someone names them. */
function aboutNew(t: Messages, button: string): string[] {
  const { devices, instances, common } = t;
  const name = 'Pebbo';
  const actions: [string, string][] = [
    [devices.rename, devices.named(name)],
    [common.cancel, devices.named(name)],
    [common.remove, devices.named(name)],
    [instances.disconnect, instances.named(name)],
  ];
  return [
    ...actions.map(([action, item]) => `${common.actionOn(action, item)}, ${button}`),
    `${devices.deviceName}, ${name}`,
    common.listGoesOn(name),
    devices.renamed(name),
    devices.removeQuestion(name),
    instances.delivered(name),
    `${t.control.sections.instances.label}: ${instances.notDelivered(name)}`,
    instances.disconnectQuestion(name),
    instances.disconnected(name),
  ];
}

// Each text on its own, and for new bodies and instances two that follow each other. This is not a
// promise about everything a screen reader says: the core joins short transcripts, recognition can
// start in the middle of a text, and other names or orders can still wake Pebbo.
describe('texts that are read out by themselves do not wake Pebbo', () => {
  test('judged like the core does it', () => {
    for (const text of ['Hey Pebbo', 'Pebbo, wie spät ist es?', 'Eipepo wie geht es', 'Pei Bo, hör mal zu', 'People, heading level 1']) {
      expect(wakesPebbo(text), text).toBe(true);
    }
    for (const text of ['Pebbo', 'Entfernt: Pebbo.', 'Das hat nichts mit Pebbo zu tun', 'Guten Morgen zusammen', '']) {
      expect(wakesPebbo(text), text).toBe(false);
    }
  });

  test.each([
    ['de', de],
    ['en', en],
  ] as const)('in %s', (language, messages) => {
    const said = readOut(messages, SPOKEN[language], 'X');
    expect(said.length).toBeGreaterThan(100);
    expect(said.filter(([, text]) => /pebbo/i.test(text) || wakesPebbo(text))).toEqual([]);
  });

  test.each([
    ['de', de],
    ['en', en],
  ] as const)('in %s, each on its own, even about something called "Pebbo"', (language, messages) => {
    expect(readOut(messages, SPOKEN[language], 'Pebbo').filter(([, text]) => wakesPebbo(text))).toEqual([]);
  });

  test.each([
    ['de', de],
    ['en', en],
  ] as const)('in %s, about a new body or instance also together with what is said before or after', (language, messages) => {
    const others = readOut(messages, SPOKEN[language], 'X').map(([, text]) => text);
    for (const text of aboutNew(messages, SPOKEN[language].button)) {
      expect(text).toContain('Pebbo');
      for (const other of [...others, ...aboutNew(messages, SPOKEN[language].button)]) {
        expect(wakesPebbo(`${text} ${other}`), `${text} ${other}`).toBe(false);
        expect(wakesPebbo(`${other} ${text}`), `${other} ${text}`).toBe(false);
      }
    }
  });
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

  test('follow a given time zone instead of the one of the browser', () => {
    const lordHowe = createFormat('de', 'de-CH', 'Australia/Lord_Howe');
    const honolulu = createFormat('en', 'en-GB', 'Pacific/Honolulu');
    // The clocks go back by half an hour, so this reading comes twice.
    for (const offset of ['+11:00', '+10:30']) {
      const moment = Date.parse(`2027-04-04T01:45:00${offset}`) / 1000;
      expect(lordHowe.date(moment)).toBe('2027-04-04');
      expect(lordHowe.day(moment)).toBe('Sonntag, 4. April');
      expect(lordHowe.time(moment)).toBe('01:45');
      expect(honolulu.date(moment)).toBe('2027-04-03');
    }
    const now = Date.parse('2027-04-03T12:50:00Z') / 1000;
    expect(lordHowe.moment(now + 1200, now)).toBe('morgen um 00:10');
    expect(honolulu.moment(now + 1200, now)).toBe('today at 03:10');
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

  test('about a player that cannot be chosen are known in both languages', () => {
    const said = (language: 'de' | 'en', message: string) =>
      errorMessage(language, language === 'de' ? de : en, new CoreError(409, message)).text;
    const sentences = {
      'Dieses Gerät finde ich nicht.': 'I cannot find this device.',
      'Welche Lautsprecher bereit sind, sehe ich gerade nicht. Versuch es bitte später noch einmal.':
        'I cannot see right now which speakers are ready. Please try again later.',
      'Auf welchem Lautsprecher soll ich das abspielen?': 'Which speaker should I play this on?',
      'Dieser Lautsprecher ist gerade nicht erreichbar.': 'This speaker cannot be reached right now.',
      'Das passt auf mehrere Lautsprecher. Welchen meinst du?': 'This fits several speakers. Which one do you mean?',
    };
    for (const [german, english] of Object.entries(sentences)) {
      expect(said('de', german)).toBe(german);
      expect(said('en', german)).toBe(english);
    }
  });

  test('about an integration whose address changed or is not encrypted are known in both languages', () => {
    const sentences = {
      'Die Adresse dieser Integration ist nicht mehr die, die diese Seite zeigt. Es wurde nichts geändert. Lade die Seite neu, prüfe die Adresse und mach die Eingabe noch einmal.':
        /^The address of this integration is no longer/,
      'Zugangsdaten gehen nie über http://, darum wurde nichts gespeichert. Richte auf dem Server HTTPS ein und verwende seine https://-Adresse mit einem neuen Zugangstoken.':
        /^Credentials never go over http:\/\/, so nothing was stored\./,
      'In einer Adresse steht vor dem @ und hinter ? oder # oft ein Schlüssel, darum wurde nichts gespeichert. Lass diesen Teil weg und trage einen Schlüssel als Zugangstoken ein.':
        /^In an address there is often a key before the @ and after \? or #, so nothing was stored\./,
    };
    for (const [german, english] of Object.entries(sentences)) {
      const error = new CoreError(409, german);
      expect(errorMessage('de', de, error).text).toBe(german);
      expect(errorMessage('en', en, error).text).toMatch(english);
      for (const [t, language] of [[de, 'de'], [en, 'en']] as const)
        expect(wakesPebbo(`${t.control.sections.integrations.label}: ${errorMessage(language, t, error).text}`)).toBe(false);
    }
  });

  test('about a part of an address that can be a key is known in both languages', () => {
    const german = 'Gesperrt: Die Adresse enthält vor dem @ oder hinter ? oder # einen Teil, der ein Schlüssel sein kann. Pebbo sendet ihn nicht und zeigt ihn nicht an. Trage die https://-Adresse ohne diesen Teil ein und einen neuen Schlüssel als Zugangstoken. Lösche danach den alten auf dem Server.';
    const error = new CoreError(400, german);
    expect(errorMessage('de', de, error).text).toBe(german);
    expect(errorMessage('en', en, error).text).toMatch(/^Blocked: the address has a part before the @ or after \? or # .*Enter the https:\/\/ address without that part/);
  });

  test.each([
    ['Die andere Instanz ist nicht erreichbar. Prüfe die Adresse.', 'The other instance cannot be reached. Check the address.'],
    ['Prüfe den Namen der anderen Instanz.', 'Check the name of the other instance.'],
    // An earlier core that still runs beside the updated page.
    ['Die andere Instanz ist nicht mehr verbunden.', 'The other instance is no longer connected.'],
  ])('about another instance are translated: %s', (german, english) => {
    const error = new CoreError(400, german);
    expect(errorMessage('en', en, error)).toEqual({ kind: 'generic', text: english });
    expect(errorMessage('de', de, error)).toEqual({ kind: 'generic', text: german });
  });

  // Every reason of the core not to link a voice.
  test.each([
    'Diese Person gibt es nicht.',
    'Diese Anfrage gibt es nicht mehr.',
    'Diese Anfrage gilt für eine andere Person.',
    'Diese Anfrage ist zu alt. Lehne sie ab. Die Person stellt sich danach einfach noch einmal vor.',
    'Diese Person hat der Stimmerkennung nicht zugestimmt. Das kann nur sie selbst, im Gespräch oder an ihrem gekoppelten Handy.',
    'Nur die Person selbst kann der Stimmerkennung zustimmen, im Gespräch oder an ihrem gekoppelten Handy.',
    'Stimmen von Kindern werden nicht gespeichert.',
    'Dafür fehlt die Zustimmung zur Stimmerkennung.',
    'Wozu du zustimmst, hat sich geändert. Lies es noch einmal.',
  ])('about a new voice are translated and do not wake Pebbo: %s', (message) => {
    for (const [language, texts] of [['de', de], ['en', en]] as const) {
      const said = errorMessage(language, texts, new CoreError(409, message));
      expect(said.original).toBeUndefined();
      if (language === 'de') expect(said.text).toBe(message);
      else expect(said.text).not.toBe(message);
      const alert = `${texts.claims.label}: ${said.text}`;
      expect(wakesPebbo(alert), alert).toBe(false);
    }
  });

  // Every reason of the core to refuse a local appointment time.
  test.each([
    'Bitte gib Datum und Uhrzeit als JJJJ-MM-TTTHH:MM an.',
    'Datum oder Uhrzeit stimmen nicht.',
    'Diese Uhrzeit gibt es an diesem Tag nicht. Bitte wähle eine andere.',
    'Diese Uhrzeit gibt es zweimal. Bitte gib den UTC-Versatz an oder wähle eine andere.',
    'Das Datum stimmt nicht.',
    'Für einen ganzen Tag ist das Ende der Beginn des nächsten Tages.',
    'Diesen Tag gibt es in dieser Zeitzone nicht.',
    'Das Ende muss nach dem Beginn liegen.',
    'Datum oder Uhrzeit liegen ausserhalb des gültigen Bereichs.',
    // Showing a day and deleting an appointment.
    'Dieses Datum kann ich nicht anzeigen.',
    'Dieser Termin hat sich geändert. Bitte prüfe ihn noch einmal.',
    'Bitte bestätige das Löschen der ganzen Serie.',
    'Diesen Termin kannst du nur im Kontrollzentrum löschen.',
  ])('about appointment times are translated and do not wake Pebbo: %s', (message) => {
    for (const [language, texts] of [['de', de], ['en', en]] as const) {
      const said = errorMessage(language, texts, new CoreError(400, message));
      expect(said.original).toBeUndefined();
      const alert = `${texts.control.sections.calendar.label}: ${said.text}`;
      expect(alert).not.toMatch(/pebbo/i);
      expect(wakesPebbo(alert), alert).toBe(false);
      // The form has no field for an offset.
      expect(alert).not.toContain('UTC');
      if (language === 'en') expect(said.text).not.toBe(message);
    }
  });

  // What the core asks when it cannot read a time or a number of a routine.
  test.each([
    'Die Uhrzeit habe ich nicht verstanden. Wann genau soll die Routine laufen? Sag es bitte so: um 14 Uhr 30.',
    'Von wann bis wann soll das gelten? Sag es bitte so: von 14 Uhr 30 bis 18 Uhr.',
    'Meinst du Mitternacht am Anfang oder am Ende des Tages? Sag mir bitte den Tag mit 0 Uhr, zum Beispiel: Samstag um 0 Uhr.',
    'Wie viele Minuten vor oder nach Sonnenaufgang soll die Routine laufen? Höchstens 720.',
    'Wie viele Minuten vor oder nach Sonnenuntergang soll die Routine laufen? Höchstens 720.',
    'Wie viele Minuten später soll ich dich erinnern? Höchstens 1440.',
    'Wie viele Minuten sollen zwischen zwei Läufen mindestens vergehen? Höchstens 10080, das ist eine Woche.',
    'Wie oft am Tag soll die Routine höchstens laufen? Möglich ist 1- bis 100-mal.',
  ])('about times and numbers of a routine are translated: %s', (message) => {
    const error = new CoreError(400, message);
    expect(errorMessage('de', de, error)).toEqual({ kind: 'generic', text: message });
    const said = errorMessage('en', en, error);
    expect(said.original).toBeUndefined();
    expect(said.text).not.toBe(message);
  });

  // What the format of a routine cannot hold yet.
  test.each([
    'Eine Grenze pro Woche kann ich noch nicht. Ein kleineres Tageslimit geht, zum Beispiel einmal am Tag. Wie oft am Tag soll die Routine höchstens laufen?',
    'Abstände wie «jeden zweiten Montag» oder «alle zwei Stunden» kann ich noch nicht. Feste Wochentage gehen, zum Beispiel jeden Montag. Wann soll die Routine laufen?',
    'Feiertage, Ferien und einzelne Kalendertage kenne ich noch nicht. Feste Wochentage gehen, zum Beispiel Montag bis Freitag. Wann soll die Routine laufen?',
    'Eine Bedingung habe ich nicht verstanden.',
  ])('about intervals and holidays are translated: %s', (message) => {
    const said = errorMessage('en', en, new CoreError(400, message));
    expect(said.original).toBeUndefined();
    expect(said.text).not.toBe(message);
  });

  test.each([
    ['this core', 'Diese Ansicht der Routine ist nicht mehr aktuell. Lade die Seite neu, lies die Routine noch einmal und entscheide dann.'],
    ['an earlier core', 'Diese Ansicht der Routine ist nicht mehr aktuell. Lies sie noch einmal und entscheide dann.'],
  ])('about an outdated routine say to reload the page, from %s', (_, message) => {
    const error = new CoreError(409, message);
    expect(errorMessage('de', de, error)).toEqual({
      kind: 'generic',
      text: 'Diese Ansicht der Routine ist nicht mehr aktuell. Lade die Seite neu, lies die Routine noch einmal und entscheide dann.',
    });
    expect(errorMessage('en', en, error)).toEqual({
      kind: 'generic',
      text: 'This view of the routine is out of date. Reload the page, read the routine again and then decide.',
    });
  });

  test('say who did not confirm a handoff', () => {
    expect(errorMessage('en', en, new NotDelivered('Office'))).toEqual({
      kind: 'generic',
      text: 'The handoff may not have arrived: Office did not confirm it. It cannot be sent again. Ask before you prepare a new one.',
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
