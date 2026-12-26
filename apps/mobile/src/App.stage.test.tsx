// @vitest-environment jsdom
/**
 * The whole app away from home against two real cores and a real relay, with made-up people. The stage
 * is set by core/tests/test_relay_app.py, which starts this file. Without it nothing here runs.
 *
 * Only the native parts of the phone are stand-ins. The requests at home, the WebSocket to the relay,
 * the cryptography on both sides and the owner's control centre are real, all on this computer.
 */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { pairingLink, type NewPhonePairing, type PhonesResponse } from '@pebbo/contracts';
import type { RelaySocket } from './relay/line';
import {
  answerDialog,
  announced,
  button,
  dialog,
  openTab,
  openUrl,
  setInBackground,
  startApp,
  tapOnceFree,
  type,
  type MemoryStore,
} from './test/phone';
import { openSocket } from './test/socket';
import { de } from './i18n/de';

interface Home {
  address: string;
  owner: number;
  name: string;
}
interface Stage {
  relay: string;
  homes: [Home, Home];
}
declare const process: { env: Record<string, string | undefined> };

const stage = process.env.PEBBO_STAGE ? (JSON.parse(process.env.PEBBO_STAGE) as Stage) : undefined;
const { relay: texts, delivery } = de.settings;
const LONG = { timeout: 8_000 };
/** The app asks for news every 15 seconds. */
const NEXT_QUESTION = { timeout: 20_000 };

/** The owner's browser on the computer of this Pebbo. */
async function control<T>(home: Home, method: string, path: string, body?: object): Promise<T> {
  const response = await fetch(`${home.address}/api/control${path}`, {
    method,
    ...(body && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  });
  if (!response.ok) throw new Error(`${method} ${path}: ${response.status} ${await response.text()}`);
  return (response.status === 204 ? undefined : await response.json()) as T;
}

/** Where Pebbo thinks the person is, and which reminders wait for them. The question itself is no sign of the phone. */
const stateOf = async ({ address }: Home) =>
  (await (await fetch(`${address}/stage/state`)).json()) as { place: string; waiting: string[] };
const invite = (home: Home) => control<NewPhonePairing>(home, 'POST', '/phones/pairings', { person_id: home.owner });
const phonesOf = async (home: Home) => (await control<PhonesResponse>(home, 'GET', '/phones')).phones;
const link = ({ address }: Home, { code, identity }: NewPhonePairing) =>
  pairingLink({ address, code, ...(identity && { identity }) });
const stored = (store: MemoryStore | undefined) =>
  store?.value ? (JSON.parse(store.value) as { token: string; relay?: { access: string } }) : undefined;

/** Leave the app and come back to it, which makes it look around. */
function comeBack(): void {
  setInBackground(true);
  setInBackground(false);
}

/** The phone's way to the relay, with everything that passes written down. */
function wire() {
  const passed: string[] = [];
  const sockets: RelaySocket[] = [];
  const open = (url: string): RelaySocket => {
    const socket = openSocket(url);
    const send = socket.send.bind(socket);
    socket.send = (data) => {
      passed.push(typeof data === 'string' ? data : new TextDecoder('latin1').decode(data));
      send(data);
    };
    sockets.push(socket);
    return socket;
  };
  return { open, passed, sockets };
}

/** A phone without any pairing. `elsewhere`: which Pebbo answers at an address, if not the right one. */
async function newPhone() {
  const line = wire();
  const elsewhere = new Map<string, string>();
  const phone = await startApp({
    paired: false,
    relay: line,
    fetch: (url, init) => {
      const { origin } = new URL(url);
      return fetch(url.replace(origin, elsewhere.get(origin) ?? origin), init);
    },
  });
  return { ...phone, ...line, elsewhere, stores: phone.services.pairings as MemoryStore[] };
}

async function pairWith(home: Home, invited?: NewPhonePairing): Promise<void> {
  openUrl(link(home, invited ?? (await invite(home))));
  if (screen.queryByRole('tab', { name: new RegExp(de.tabs.settings) })) await answerDialog(de.pebbos.next);
  await tapOnceFree(de.pairing.submit);
  await screen.findByRole('tab', { name: new RegExp(de.tabs.settings) }, LONG);
}

async function allowRelay(): Promise<void> {
  openTab(de.tabs.settings);
  dialog.title = '';
  await tapOnceFree(texts.on);
  await waitFor(() => expect(dialog.title).toBe(texts.agreeTitle), LONG);
  expect(dialog.text).toContain(stage?.relay);
  await answerDialog(texts.agree);
  await screen.findByText(stage?.relay ?? '', undefined, LONG);
}

const see = (text: string) => screen.findByText(text, undefined, LONG);

test('the network guard also checks the WebSocket of this file', () => {
  expect(() => openSocket('ws://192.0.2.1/v1/phone')).toThrow('blocked in tests');
});

describe.runIf(stage)('on the stage', { timeout: 60_000 }, () => {
  const [alex, robin] = stage?.homes ?? ([] as unknown as [Home, Home]);

  test('at home directly, elsewhere over the relay, and back', async () => {
    const { network, passed, sockets, elsewhere, stores } = await newPhone();
    await pairWith(alex);
    await allowRelay();
    expect(await see(texts.home)).toBeTruthy();
    comeBack();
    expect(await see(delivery.places.home)).toBeTruthy();
    expect(sockets).toHaveLength(0);

    network.home = false;
    comeBack();
    expect(await see(texts.away)).toBeTruthy();
    expect(await see(delivery.places.away)).toBeTruthy();

    // Chat, and a request to unlock the door, which the person approves from there.
    openTab(de.tabs.chat);
    type(de.chat.placeholder, 'Bitte die Haustür aufschliessen');
    await tapOnceFree(de.chat.send);
    expect(await see('Alex hat gehört: Bitte die Haustür aufschliessen')).toBeTruthy();
    comeBack();
    openTab(de.tabs.approvals);
    await tapOnceFree('Freigeben: Haustür aufschliessen');
    await answerDialog(de.approvals.approve);
    expect((await screen.findByRole('alert', undefined, LONG)).textContent).toContain(de.approvals.states.done);

    // Reminders and memories, read and deleted.
    openTab(de.tabs.reminders);
    await see('Blumen von Alex');
    await tapOnceFree(`${de.reminders.remove}: Blumen von Alex`);
    await answerDialog(de.reminders.remove);
    await waitFor(() => expect(screen.queryByText('Blumen von Alex')).toBeNull(), LONG);
    openTab(de.tabs.memories);
    await see('Alex mag Tee');
    await tapOnceFree(`${de.memories.remove}: Alex mag Tee`);
    await answerDialog(de.memories.remove);
    await waitFor(() => expect(screen.queryByText('Alex mag Tee')).toBeNull(), LONG);

    // A reminder that is due now waits in the app instead of being said at home, until it is seen.
    openTab(de.tabs.chat);
    type(de.chat.placeholder, 'Erinnere mich jetzt an den Tee');
    await tapOnceFree(de.chat.send);
    // The card is on two tabs.
    await screen.findAllByText('Tee abgiessen', undefined, NEXT_QUESTION);
    expect((await stateOf(alex)).waiting).toEqual(['Tee abgiessen']);
    await tapOnceFree(de.due.seen);
    await waitFor(async () => expect((await stateOf(alex)).waiting).toEqual([]), LONG);
    expect(screen.queryAllByText('Tee abgiessen')).toHaveLength(0);

    // The connection breaks. That says nothing about the person. The next question gets another one.
    openTab(de.tabs.settings);
    const before = sockets.length;
    sockets.at(-1)?.close();
    await new Promise((resolve) => setTimeout(resolve, 200));
    expect((await stateOf(alex)).place).toBe('away');
    await tapOnceFree(de.settings.check);
    await waitFor(() => expect(sockets.length).toBeGreaterThan(before), LONG);
    expect(await see(texts.away)).toBeTruthy();
    expect((await stateOf(alex)).place).toBe('away');

    // In another Wi-Fi another Pebbo has the same address. It does not count as home.
    elsewhere.set(alex.address, robin.address);
    network.home = true;
    comeBack();
    await new Promise((resolve) => setTimeout(resolve, 500));
    expect(await see(texts.away)).toBeTruthy();
    expect(await see(delivery.places.away)).toBeTruthy();
    expect(stored(stores[0])?.token).toBeTruthy();

    // Back at home.
    elsewhere.clear();
    comeBack();
    expect(await see(texts.home)).toBeTruthy();
    comeBack();
    expect(await see(delivery.places.home)).toBeTruthy();

    // The relay got its own access and nothing that can be read.
    const { token, relay } = stored(stores[0]) ?? { token: '-' };
    const all = passed.join('\n');
    expect(all).toContain(relay?.access);
    for (const secret of [token, 'Haustür', '/api/app', '"open"']) expect(all).not.toContain(secret);
  });

  test('a second phone that stays at home makes Pebbo unsure, not wrong', async () => {
    const { network } = await newPhone();
    await pairWith(alex);
    await allowRelay();
    const { code } = await invite(alex);
    const json = { 'Content-Type': 'application/json' };
    const paired = await fetch(`${alex.address}/api/app/pair`, {
      method: 'POST',
      headers: json,
      body: JSON.stringify({ code, name: 'Liegt zu Hause' }),
    });
    const { token } = (await paired.json()) as { token: string };
    await fetch(`${alex.address}/api/app/me`, { headers: { Authorization: `Bearer ${token}` } });
    network.home = false;
    comeBack();
    expect(await see(texts.away)).toBeTruthy();
    expect(await see(delivery.places.unknown)).toBeTruthy();
    for (const { id } of await phonesOf(alex)) await control(alex, 'DELETE', `/phones/${id}`);
    // The app hears it at once and says so with its next question, which it asks every 15 seconds.
    expect(await screen.findByText(de.notices.ended, undefined, NEXT_QUESTION)).toBeTruthy();
  });

  test('two Pebbos stay apart, and the end of one pairing leaves the other', async () => {
    const { network, stores } = await newPhone();
    await pairWith(alex);
    await allowRelay();
    openTab(de.tabs.settings);
    fireEvent.click(button(de.pebbos.add));
    await pairWith(robin);
    await allowRelay();
    network.home = false;
    comeBack();
    openTab(de.tabs.reminders);
    expect(await see('Blumen von Robin')).toBeTruthy();
    openTab(de.tabs.settings);
    expect(await see(texts.away)).toBeTruthy();

    // The owner of the second removes the phone in the control centre.
    const [first, second] = [stored(stores[0]), stored(stores[1])];
    expect(first?.token).not.toBe(second?.token);
    expect(first?.relay?.access).not.toBe(second?.relay?.access);
    const [phone] = await phonesOf(robin);
    await control(robin, 'DELETE', `/phones/${phone?.id}`);
    await waitFor(() => expect(stores[1]?.value).toBeNull(), NEXT_QUESTION);
    expect(dialog.text).toContain('hat die Kopplung mit diesem Handy beendet');
    expect(stored(stores[0])).toMatchObject({ token: first?.token });
    await waitFor(() => expect(screen.queryByText('Blumen von Robin')).toBeNull(), LONG);
    openTab(de.tabs.chat);
    type(de.chat.placeholder, 'Hallo');
    await tapOnceFree(de.chat.send);
    expect(await see('Alex hat gehört: Hallo')).toBeTruthy();
  });

  test('the owner switches the relay off and on, and the pairing stays', async () => {
    const { network, stores } = await newPhone();
    await pairWith(robin);
    await allowRelay();
    network.home = false;
    comeBack();
    expect(await see(texts.away)).toBeTruthy();
    const address = stage?.relay ?? '';
    await control(robin, 'PUT', '/relay', { shown: address, address, enabled: false });
    comeBack();
    expect(await see(texts.nowhere)).toBeTruthy();
    expect((await screen.findAllByText(de.errors.relayDown, undefined, LONG)).length).toBeGreaterThan(0);
    expect(stored(stores[0])?.token).toBeTruthy();
    await control(robin, 'PUT', '/relay', { shown: address, address, enabled: true });
    await waitFor(async () => {
      expect((await control<{ state: string }>(robin, 'GET', '/relay')).state).toBe('connected');
    }, LONG);
    comeBack();
    expect(await see(texts.away)).toBeTruthy();
  });

  test('unpairs from there, and Pebbo knows', async () => {
    const { network, stores } = await newPhone();
    const before = (await phonesOf(alex)).length;
    await pairWith(alex);
    await allowRelay();
    expect(await phonesOf(alex)).toHaveLength(before + 1);
    network.home = false;
    comeBack();
    expect(await see(texts.away)).toBeTruthy();
    await tapOnceFree(de.settings.unpair);
    await answerDialog(de.settings.unpair);
    expect(await see(de.pairing.title)).toBeTruthy();
    expect(announced).toContain(de.settings.unpaired);
    expect(stores[0]?.value).toBeNull();
    expect(await phonesOf(alex)).toHaveLength(before);
  });

  test('a Pebbo that is not the one of the QR code gets nothing but the hello', async () => {
    const { network, passed, stores } = await newPhone();
    const [own, other] = [await invite(alex), await invite(robin)];
    await pairWith(alex, { ...own, identity: other.identity });
    await allowRelay();
    network.home = false;
    comeBack();
    // Pebbo names a new phone to the relay only once a removed one, here of the test before, heard of it.
    expect((await screen.findAllByText(de.errors.relayUntrusted, undefined, NEXT_QUESTION)).length).toBeGreaterThan(0);
    // Who the phone wants to reach, and its public key, for every try.
    for (const frame of passed) expect(frame.startsWith('{"v":1,') || frame.length === 67).toBe(true);
    expect(stored(stores[0])?.token).toBeTruthy();
  });
});
