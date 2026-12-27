/**
 * The core answers with German messages. The control centre translates the ones it knows and
 * quotes any other message as it is, so nothing gets lost when the core learns a new one.
 */
import { CoreError, NotDelivered } from '../control/api';
import type { Language, Messages } from './index';

interface Translation {
  de: string;
  en: string;
}

const same = (de: string, en: string): [string, Translation] => [de, { de, en }];

const OUTDATED_ROUTINE: Translation = {
  de: 'Diese Ansicht der Routine ist nicht mehr aktuell. Lade die Seite neu, lies die Routine noch einmal und entscheide dann.',
  en: 'This view of the routine is out of date. Reload the page, read the routine again and then decide.',
};

const KNOWN = new Map<string, Translation>([
  // People and voices
  same('Diese Person gibt es nicht.', 'This person does not exist.'),
  same('Gib einen Namen ein.', 'Enter a name.'),
  same('Die erste Person ist der Besitzer.', 'The first person is the owner.'),
  same('Es gibt schon einen Besitzer.', 'There is already an owner.'),
  same('Der Besitzer kann nicht entfernt werden.', 'The owner cannot be removed.'),
  same(
    'Diese Person hat der Stimmerkennung nicht zugestimmt. Das kann nur sie selbst, im Gespräch oder an ihrem gekoppelten Handy.',
    'This person has not agreed to voice recognition. Only they can do that, in a conversation or on their paired phone.',
  ),
  same(
    'Nur die Person selbst kann der Stimmerkennung zustimmen, im Gespräch oder an ihrem gekoppelten Handy.',
    'Only the person themselves can agree to voice recognition, in a conversation or on their paired phone.',
  ),
  same('Stimmen von Kindern werden nicht gespeichert.', 'The voices of children are not stored.'),
  same('Dafür fehlt die Zustimmung zur Stimmerkennung.', 'The consent to voice recognition is missing for this.'),
  same('Wozu du zustimmst, hat sich geändert. Lies es noch einmal.', 'What you agree to has changed. Please read it again.'),
  same('Diese Anfrage gibt es nicht mehr.', 'This request no longer exists.'),
  same('Diese Anfrage gilt für eine andere Person.', 'This request is for another person.'),
  same(
    'Diese Anfrage ist zu alt. Lehne sie ab. Die Person stellt sich danach einfach noch einmal vor.',
    'This request is too old. Reject it. The person then simply introduces themselves again.',
  ),
  ['A person needs a name.', { de: 'Gib einen Namen ein.', en: 'Enter a name.' }],
  ['This Pebbo already has an owner.', { de: 'Es gibt schon einen Besitzer.', en: 'There is already an owner.' }],
  // Memory and reminders
  same('Diesen Eintrag gibt es nicht mehr.', 'This entry no longer exists.'),
  same(
    'Dieser Eintrag wurde inzwischen geändert. Es ist nichts passiert.',
    'This entry has changed in the meantime. Nothing was done.',
  ),
  same('Eine Gesprächszusammenfassung lässt sich nicht ändern.', 'A conversation summary cannot be changed.'),
  same('Der Eintrag ist leer.', 'The entry is empty.'),
  same('Diese Erinnerung ist nicht mehr offen.', 'This reminder is no longer open.'),
  ['A memory needs text.', { de: 'Der Eintrag ist leer.', en: 'The entry is empty.' }],
  // Bodies and phones
  same(
    'Kein Gerät zeigt diesen Code. Prüfe ihn oder starte das Gerät neu.',
    'No device shows this code. Check it or restart the device.',
  ),
  same('Dieses Gerät gibt es nicht.', 'This device does not exist.'),
  same('Dieses Handy gibt es nicht.', 'This phone does not exist.'),
  same('Diese Kopplung ist nicht mehr offen.', 'This pairing is no longer open.'),
  // Routines
  same('An welchen Wochentagen soll die Routine laufen?', 'Which days of the week should the routine run on?'),
  same(
    'Eine Angabe zum Start habe ich nicht verstanden. Wann soll die Routine laufen?',
    'Something about the start was not understood. When should the routine run?',
  ),
  same(
    'Die Uhrzeit habe ich nicht verstanden. Wann genau soll die Routine laufen? Sag es bitte so: um 14 Uhr 30.',
    'The time was not understood. When exactly should the routine run? Please say it like this: at 2:30 pm.',
  ),
  same(
    'Von wann bis wann soll das gelten? Sag es bitte so: von 14 Uhr 30 bis 18 Uhr.',
    'From when until when should this apply? Please say it like this: from 2:30 pm to 6 pm.',
  ),
  same(
    'Meinst du Mitternacht am Anfang oder am Ende des Tages? Sag mir bitte den Tag mit 0 Uhr, zum Beispiel: Samstag um 0 Uhr.',
    'Do you mean midnight at the start or at the end of the day? Please name the day with 12 am, for example: Saturday at 12 am.',
  ),
  same(
    'Wie viele Minuten vor oder nach Sonnenaufgang soll die Routine laufen? Höchstens 720.',
    'How many minutes before or after sunrise should the routine run? At most 720.',
  ),
  same(
    'Wie viele Minuten vor oder nach Sonnenuntergang soll die Routine laufen? Höchstens 720.',
    'How many minutes before or after sunset should the routine run? At most 720.',
  ),
  same(
    'Wie viele Minuten später soll ich dich erinnern? Höchstens 1440.',
    'How many minutes later should the reminder come? At most 1440.',
  ),
  same(
    'Wie viele Minuten sollen zwischen zwei Läufen mindestens vergehen? Höchstens 10080, das ist eine Woche.',
    'How many minutes should pass between two runs at least? At most 10080, which is one week.',
  ),
  same(
    'Wie oft am Tag soll die Routine höchstens laufen? Möglich ist 1- bis 100-mal.',
    'How often may the routine run per day at most? 1 to 100 times are possible.',
  ),
  same(
    'Was genau ich dann tun soll, habe ich nicht verstanden. Sag es bitte noch einmal.',
    'What exactly to do then was not understood. Please say it again.',
  ),
  same(
    'Eine Grenze pro Woche kann ich noch nicht. Ein kleineres Tageslimit geht, zum Beispiel einmal am Tag. Wie oft am Tag soll die Routine höchstens laufen?',
    'A limit per week is not possible yet. A lower daily limit is, for example once a day. How often may the routine run per day at most?',
  ),
  same('Eine Bedingung habe ich nicht verstanden.', 'One of the conditions was not understood.'),
  same(
    'Abstände wie «jeden zweiten Montag» oder «alle zwei Stunden» kann ich noch nicht. Feste Wochentage gehen, zum Beispiel jeden Montag. Wann soll die Routine laufen?',
    'Intervals such as “every second Monday” or “every two hours” are not possible yet. Fixed days of the week are, for example every Monday. When should the routine run?',
  ),
  same(
    'Feiertage, Ferien und einzelne Kalendertage kenne ich noch nicht. Feste Wochentage gehen, zum Beispiel Montag bis Freitag. Wann soll die Routine laufen?',
    'Public holidays, school holidays and single dates are not known yet. Fixed days of the week are possible, for example Monday to Friday. When should the routine run?',
  ),
  same('Diese Routine gibt es nicht mehr.', 'This routine no longer exists.'),
  same(
    'Der Server ist nicht eindeutig. Verbinde die passenden Server erneut, um ihre Werkzeuge zu prüfen. Bleibt der Name mehrdeutig, gib den Servern unterschiedliche Namen.',
    'More than one server could match. Reconnect the matching servers to check their tools. If the name is still ambiguous, give the servers distinct names.',
  ),
  same(
    'Der Server ist neuer als die Routine. Prüfe das Gerät und den Schritt.',
    'The server was added after the routine. Check the device and the step.',
  ),
  same(OUTDATED_ROUTINE.de, OUTDATED_ROUTINE.en),
  // An earlier core sends this while it still runs beside the updated page.
  ['Diese Ansicht der Routine ist nicht mehr aktuell. Lies sie noch einmal und entscheide dann.', OUTDATED_ROUTINE],
  same('Diese Seite ist älter als der Kern. Lade sie bitte neu.', 'This page is older than the core. Please reload it.'),
  same('Diese Routine hat die Person noch nicht bestätigt.', 'The person has not confirmed this routine yet.'),
  same('Die Routine braucht einen Namen.', 'The routine needs a name.'),
  same('Diese Routine startet nicht zu einer Uhrzeit.', 'This routine does not start at a set time.'),
  same(
    'Diesen Schritt kannst du hier nicht ändern. Bring mir die Routine dafür neu bei.',
    'This step cannot be changed here. Teach Pebbo the routine again instead.',
  ),
  same('Der Text darf nicht leer sein.', 'The text must not be empty.'),
  same('Ein Entwurf kann nicht pausiert werden.', 'A draft cannot be paused.'),
  same(
    'Diese Routine kann nur ein Besitzer freigeben, und es gibt keinen.',
    'Only an owner can approve this routine, and there is none.',
  ),
  // Approvals
  same('Diese Freigabe gibt es nicht.', 'This approval does not exist.'),
  same('Diese Freigabe kannst du nicht erteilen.', 'You cannot give this approval.'),
  same('Diese Freigabe ist nicht mehr offen.', 'This approval is no longer open.'),
  // Calendar
  same('Datum oder Uhrzeit stimmen nicht.', 'The date or time is not valid.'),
  same('Das Datum stimmt nicht.', 'The date is not valid.'),
  same(
    'Datum oder Uhrzeit liegen ausserhalb des gültigen Bereichs.',
    'The date or time is outside the valid range.',
  ),
  same('Bitte gib Datum und Uhrzeit als JJJJ-MM-TTTHH:MM an.', 'Please enter the date and time as YYYY-MM-DDTHH:MM.'),
  same(
    'Diese Uhrzeit gibt es an diesem Tag nicht. Bitte wähle eine andere.',
    'This time does not exist on that day. Please choose another one.',
  ),
  [
    'Diese Uhrzeit gibt es zweimal. Bitte gib den UTC-Versatz an oder wähle eine andere.',
    // The form has no field for an offset.
    {
      de: 'Diese Uhrzeit gibt es an diesem Tag zweimal. Bitte wähle eine andere.',
      en: 'This time occurs twice on that day. Please choose another one.',
    },
  ],
  same('Diesen Tag gibt es in dieser Zeitzone nicht.', 'This day does not exist in this time zone.'),
  same(
    'Für einen ganzen Tag ist das Ende der Beginn des nächsten Tages.',
    'A whole day ends when the next day begins.',
  ),
  same('Das Ende muss nach dem Beginn liegen.', 'The end must be after the start.'),
  same('Diesen Kalender gibt es nicht mehr.', 'This calendar no longer exists.'),
  same('Der Termin konnte nicht gelesen werden.', 'The appointment could not be read.'),
  same('Diesen Termin gibt es nicht mehr.', 'This appointment no longer exists.'),
  same('Dieser Termin hat sich geändert. Bitte prüfe ihn noch einmal.', 'This appointment has changed. Please check it again.'),
  same('Bitte bestätige das Löschen der ganzen Serie.', 'Please confirm that the whole series is to be deleted.'),
  same('Diesen Termin kannst du nur im Kontrollzentrum löschen.', 'You can only delete this appointment in the control centre.'),
  same('Dieses Datum kann ich nicht anzeigen.', 'This date cannot be shown.'),
  same('Termine aus einem abonnierten Kalender sind nur lesbar.', 'Appointments from a subscribed calendar are read-only.'),
  same('Der Kalender konnte nicht gelesen werden.', 'The calendar could not be read.'),
  same('Der Kalender ist zu gross.', 'The calendar is too large.'),
  same('Externer Host nicht freigegeben.', 'The external host is not allowed.'),
  same('Die Adresse muss mit https:// oder webcal:// beginnen.', 'The address must start with https:// or webcal://.'),
  same('Bitte keine Zugangsdaten in der Adresse.', 'Please do not put credentials in the address.'),
  same(
    'Kalender ausserhalb des Heimnetzes gehen nur über https://.',
    'Calendars outside the home network only work over https://.',
  ),
  ['An event needs a title.', { de: 'Der Termin braucht einen Titel.', en: 'The appointment needs a title.' }],
  // Integrations
  same('Diese Integration gibt es nicht.', 'This integration does not exist.'),
  same(
    'Die Adresse dieser Integration ist nicht mehr die, die diese Seite zeigt. Es wurde nichts geändert. Lade die Seite neu, prüfe die Adresse und mach die Eingabe noch einmal.',
    'The address of this integration is no longer the one this page shows. Nothing was changed. Reload the page, check the address and enter it again.',
  ),
  same('Eine Integration mit diesem Namen gibt es schon.', 'There is already an integration with this name.'),
  same('Der Server hat den Zugangstoken abgelehnt.', 'The server rejected the access token.'),
  same(
    'Gesperrt: Pebbo sendet keine Zugangsdaten über http://. Richte auf dem Server HTTPS ein und trage seine https://-Adresse mit einem neuen Zugangstoken ein. Lösche danach den alten auf dem Server.',
    'Blocked: Pebbo sends no credentials over http://. Set up HTTPS on the server and enter its https:// address with a new access token. Then delete the old one on the server.',
  ),
  same(
    'Gesperrt: Die Adresse enthält vor dem @ oder hinter ? oder # einen Teil, der ein Schlüssel sein kann. Pebbo sendet ihn nicht und zeigt ihn nicht an. Trage die https://-Adresse ohne diesen Teil ein und einen neuen Schlüssel als Zugangstoken. Lösche danach den alten auf dem Server.',
    'Blocked: the address has a part before the @ or after ? or # that can be a key. Pebbo does not send it and does not show it. Enter the https:// address without that part and a new key as the access token. Then delete the old one on the server.',
  ),
  same(
    'In einer Adresse steht vor dem @ und hinter ? oder # oft ein Schlüssel, darum wurde nichts gespeichert. Lass diesen Teil weg und trage einen Schlüssel als Zugangstoken ein.',
    'In an address there is often a key before the @ and after ? or #, so nothing was stored. Leave that part out and enter a key as the access token.',
  ),
  same(
    'Gesperrt: Eine öffentliche Adresse erreicht Pebbo nur über https://.',
    'Blocked: Pebbo reaches a public address over https:// only.',
  ),
  same(
    'Zugangsdaten gehen nie über http://, darum wurde nichts gespeichert. Richte auf dem Server HTTPS ein und verwende seine https://-Adresse mit einem neuen Zugangstoken.',
    'Credentials never go over http://, so nothing was stored. Set up HTTPS on the server and use its https:// address with a new access token.',
  ),
  same(
    'Das ist der bisherige Zugangstoken. Erstelle auf dem Server einen neuen für die https://-Adresse und lösche dort den alten.',
    'This is the previous access token. Create a new one on the server for the https:// address and delete the old one there.',
  ),
  same(
    'Das Zertifikat des Servers ist nicht gültig, nicht vertrauenswürdig oder gehört nicht zu dieser Adresse. Pebbo hat die Verbindung abgebrochen, bevor der Zugangstoken gesendet wurde.',
    'The server’s certificate is not valid, not trusted or not for this address. Pebbo ended the connection before the access token was sent.',
  ),
  same(
    'Der Server leitet auf eine andere Adresse um, und Pebbo folgt dem nicht. Trage die Adresse ein, unter der er direkt antwortet.',
    'The server redirects to another address, and Pebbo does not follow. Enter the address at which it answers directly.',
  ),
  same(
    'Diese Adresse liegt nicht im Heimnetz. Erlaube die öffentliche Adresse ausdrücklich, wenn du ihr vertraust.',
    'This address is not on the home network. Allow the public address explicitly if you trust it.',
  ),
  same('Die Adresse muss mit http:// oder https:// beginnen.', 'The address must start with http:// or https://.'),
  same(
    'Diese Adresse lässt sich nicht eindeutig lesen. Schreibe sie in der Form http://host:port/pfad: als Host einen Namen aus Buchstaben, Ziffern, Punkten, Bindestrichen und Unterstrichen oder eine IP-Adresse in üblicher Schreibweise, ohne Rückstrich.',
    'This address cannot be read in one way only. Write it as http://host:port/path: as the host a name of letters, digits, dots, hyphens and underscores or an IP address in its usual notation, without a backslash.',
  ),
  same(
    'Diese Adresse erreicht in Home Assistant alle Entitäten. Verwende die Adresse, die auf /api/mcp/assist endet: Sie enthält nur die Geräte, die für Assist freigegeben sind.',
    'In Home Assistant this address reaches every entity. Use the address that ends in /api/mcp/assist: it holds only the devices exposed to Assist.',
  ),
  same(
    'Der gespeicherte Zugangstoken gilt nur für die bisherige Adresse. Gib den Zugangstoken für die neue Adresse neu ein.',
    'The stored access token is only for the previous address. Enter the access token for the new address again.',
  ),
  same('Diese Adresse finde ich nicht.', 'This address cannot be found.'),
  same(
    'Nicht erreichbar. Läuft der Server und stimmt die Adresse?',
    'Not reachable. Is the server running and is the address correct?',
  ),
  same(
    'Nicht erreichbar. Läuft der Server und stimmt die Adresse? Über http:// verbindet Pebbo nach einem Ausfall nicht von selbst: Wähle dann «Neu verbinden».',
    'Not reachable. Is the server running and is the address correct? Over http:// Pebbo does not connect again by itself after an outage. Choose “Reconnect” then.',
  ),
  same(
    'Diese Adresse finde ich nicht. Über http:// verbindet Pebbo nach einem Ausfall nicht von selbst: Wähle dann «Neu verbinden».',
    'This address cannot be found. Over http:// Pebbo does not connect again by itself after an outage. Choose “Reconnect” then.',
  ),
  same('Ausgeschaltet.', 'Turned off.'),
  same('Noch nicht verbunden.', 'Not connected yet.'),
  same(
    'Werkzeuge mit mehrdeutigen Namen wurden übersprungen. Gib Servern oder Werkzeugen am Anfang unterschiedliche Namen und verbinde sie erneut.',
    'Tools with ambiguous names were skipped. Give servers or tools distinct names near the beginning and reconnect.',
  ),
  // Compute devices
  same('Die Adresse muss mit http:// beginnen.', 'The address must start with http://.'),
  same('Rechner müssen im Heimnetz oder im privaten VPN sein.', 'Computers must be on the home network or in the private VPN.'),
  same('Diesen Rechner gibt es nicht mehr.', 'This computer is no longer listed.'),
  same(
    'Diesen Rechner gibt es nicht oder er lässt sich nicht entfernen.',
    'This computer does not exist or cannot be removed.',
  ),
  same(
    'Diesen Rechner gibt es nicht oder seine Adresse steht in den Einstellungen.',
    'This computer does not exist, or its address is in the settings.',
  ),
  // Providers outside the home
  same('Diesen Anbieter gibt es nicht mehr.', 'This provider no longer exists.'),
  same('Diese Person hat diesem Anbieter nicht zugestimmt.', 'This person has not agreed to this provider.'),
  same('Fragen von Kindern gehen nie an einen Anbieter.', 'Questions of children never go to a provider.'),
  same(
    'Sieh dir zuerst an, was dieser Anbieter bekäme. Die Vorschau gilt nicht mehr.',
    'First look at what this provider would get. The preview is no longer valid.',
  ),
  same('Die Adresse muss mit https:// beginnen.', 'The address must start with https://.'),
  same(
    'Die Adresse darf weder Benutzername, Passwort noch Zusätze mit ? oder # enthalten.',
    'The address must not contain a user name, a password or additions with ? or #.',
  ),
  same(
    'Ein Anbieter braucht einen vollständigen Namen im Internet. Rechner zu Hause gehören zu «Rechner».',
    'A provider needs a full name on the internet. Computers at home belong under “Computers”.',
  ),
  same(
    'Der Pfad der Adresse stimmt nicht. Er sieht meistens so aus: /v1',
    'The path of the address is not right. It usually looks like this: /v1',
  ),
  same('Der Schlüssel darf keine Leerzeichen oder Sonderzeichen enthalten.', 'The key must not contain spaces or special characters.'),
  same(
    'Dieser Schlüssel gehört schon zu einer anderen Person. Jede Person braucht ihren eigenen.',
    'This key already belongs to another person. Each person needs their own.',
  ),
  same(
    'Zugangsdaten können gerade nicht sicher gespeichert werden. «pebbo doctor» sagt, was fehlt.',
    'Credentials cannot be stored safely right now. “pebbo doctor” says what is missing.',
  ),
  // The relay
  same(
    'Lege zuerst die Identität an. Ohne sie kann kein Handy prüfen, ob es mit deinem Pebbo spricht.',
    'Create the identity first. Without it no phone can check that it is talking to your Pebbo.',
  ),
  same(
    'Dieser Pebbo hat schon eine Identität. Hier wird sie nie ersetzt.',
    'This Pebbo already has an identity. It is never replaced here.',
  ),
  same(
    'Die Identität konnte nicht angelegt werden. Versuche es noch einmal.',
    'The identity could not be created. Try again.',
  ),
  same(
    'Die Identität ist angelegt, aber nicht alles wurde aufgeräumt. Prüfe sie, bevor du ein Handy koppelst.',
    'The identity is created, but not everything was tidied up. Check it before you pair a phone.',
  ),
  same('Die Adresse muss mit wss:// beginnen.', 'The address must start with wss://.'),
  same(
    'Die Adresse besteht nur aus wss:// und dem Namen des Servers, zum Beispiel wss://relay.example.org.',
    'The address is only wss:// and the name of the server, for example wss://relay.example.org.',
  ),
  same('Gib zuerst die Adresse des Relays ein.', 'Enter the address of the relay first.'),
  same(
    'Das Relay wurde inzwischen geändert. Sieh es dir noch einmal an.',
    'The relay was changed in the meantime. Have another look at it.',
  ),
  // Two instances
  same('Diese Instanz ist nicht verbunden.', 'This instance is not connected.'),
  same('Dieser Code ist ungültig oder abgelaufen.', 'This code is invalid or has expired.'),
  same('Die andere Instanz ist nicht erreichbar.', 'The other instance cannot be reached.'),
  same(
    'Die andere Instanz ist nicht erreichbar. Prüfe die Adresse.',
    'The other instance cannot be reached. Check the address.',
  ),
  same('Prüfe den Namen der anderen Instanz.', 'Check the name of the other instance.'),
  same('Die Kopplung hat nicht geklappt.', 'Pairing did not work.'),
  same('Diese Übergabe wartet nicht mehr auf eine Freigabe.', 'This handoff is no longer waiting for approval.'),
  // An earlier core sends these while it still runs beside the updated page.
  same('Die andere Instanz ist nicht mehr verbunden.', 'The other instance is no longer connected.'),
  same('Die Übergabe konnte nicht gespeichert werden.', 'The handoff could not be saved.'),
  same('Die Übergabe ist verschwunden.', 'The handoff is gone.'),
  [
    'Only http and https addresses are allowed.',
    { de: 'Die Adresse muss mit http:// oder https:// beginnen.', en: 'The address must start with http:// or https://.' },
  ],
  same('Das hat nicht geklappt.', 'That did not work.'),
  // Players
  same('Dieses Gerät finde ich nicht.', 'I cannot find this device.'),
  same(
    'Welche Lautsprecher bereit sind, sehe ich gerade nicht. Versuch es bitte später noch einmal.',
    'I cannot see right now which speakers are ready. Please try again later.',
  ),
  same('Auf welchem Lautsprecher soll ich das abspielen?', 'Which speaker should I play this on?'),
  same('Dieser Lautsprecher ist gerade nicht erreichbar.', 'This speaker cannot be reached right now.'),
  same('Das passt auf mehrere Lautsprecher. Welchen meinst du?', 'This fits several speakers. Which one do you mean?'),
]);

/** Messages that contain a name or a number, with it as the first group. */
const PATTERNS: [RegExp, Record<Language, (name: string) => string>][] = [
  [
    /^Es gibt schon jemanden namens (.+)\.$/,
    { de: (name) => `Es gibt schon jemanden namens ${name}.`, en: (name) => `There is already someone called ${name}.` },
  ],
  [
    /^Der Host (.+) liegt ausserhalb des Heimnetzes und ist nicht freigegeben\.$/,
    {
      de: (host) => `Der Host ${host} liegt ausserhalb des Heimnetzes und ist nicht freigegeben.`,
      en: (host) => `The host ${host} is outside the home network and is not allowed.`,
    },
  ],
  // Python's own words when a calendar cannot be downloaded
  [
    /^HTTP Error (\d{3})\b/,
    { de: (status) => `Der Server antwortet mit Fehler ${status}.`, en: (status) => `The server answers with error ${status}.` },
  ],
  [/^<urlopen error (.*)>$/, { de: () => 'Der Server ist nicht erreichbar.', en: () => 'The server cannot be reached.' }],
];

/** A message of the core in the chosen language, or nothing if it is not known. */
export function translateFromCore(language: Language, message: string): string | undefined {
  const known = KNOWN.get(message.trim());
  if (known) return known[language];
  for (const [pattern, translate] of PATTERNS) {
    const name = pattern.exec(message.trim())?.[1];
    if (name !== undefined) return translate[language](name);
  }
  return undefined;
}

/** The web framework's own words say less than the texts here. */
const FRAMEWORK_WORDS = new Set(['Not Found', 'Forbidden', 'Method Not Allowed', 'Internal Server Error']);

export type ErrorKind = 'unreachable' | 'forbidden' | 'missing' | 'generic';

export interface ErrorMessage {
  kind: ErrorKind;
  text: string;
  /** The core's own words when there is no translation. They are German. */
  original?: string;
}

/** What went wrong, in the chosen language. */
export function errorMessage(language: Language, t: Messages, error: unknown): ErrorMessage {
  if (error instanceof NotDelivered) return { kind: 'generic', text: t.instances.notDelivered(error.peer) };
  if (!(error instanceof CoreError)) return { kind: 'unreachable', text: t.errors.unreachable };
  const kind: ErrorKind = error.status === 403 ? 'forbidden' : error.status === 404 ? 'missing' : 'generic';
  if (error.detail && !FRAMEWORK_WORDS.has(error.detail)) {
    const known = translateFromCore(language, error.detail);
    if (known) return { kind, text: known };
    if (language === 'de') return { kind, text: error.detail };
    return { kind, text: t.errors.coreSays, original: error.detail };
  }
  if (error.status === 403) return { kind, text: t.errors.forbidden };
  if (error.status === 404) return { kind, text: t.errors.missing };
  if (error.status === 422) return { kind, text: t.errors.invalid };
  // The development proxy and the browser answer with a gateway error when the core is not running.
  if ([502, 503, 504].includes(error.status)) return { kind: 'unreachable', text: t.errors.unreachable };
  return { kind, text: error.status >= 500 ? t.errors.server : t.errors.generic };
}
