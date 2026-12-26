// @vitest-environment jsdom
/** The app away from home (decision 171), with made-up Pebbos behind a relay in memory. */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import type { RelayAccess } from '@pebbo/contracts';
import { FakeRelay, RELAY_ADDRESS, RelayedPebbo } from './test/relay';
import {
  ADDRESS,
  announced,
  answerDialog,
  approval,
  button,
  CREDENTIALS,
  dialog,
  FakePebbo,
  later,
  memoryStore,
  openTab,
  openUrl,
  routine,
  setInBackground,
  settle,
  startApp,
  tapOnceFree,
  type,
  type MemoryStore,
} from './test/phone';
import { de } from './i18n/de';
import { en } from './i18n/en';

const OFFICE = 'http://192.168.1.30:8100';
const texts = de.settings.relay;
const reminder = (id: number, text: string) => ({ id, person_id: 2, text, due_at: 4_000_000_000, due_text: 'später' });

/** A made-up Pebbo that a phone with this token can reach over the relay. */
function reachable(address: string, token: string, instance: string) {
  const pebbo = Object.assign(new FakePebbo(address), { instance, token });
  const relayed = new RelayedPebbo(address, pebbo.fetch);
  const access = relayed.admit(token);
  pebbo.relay = access;
  return { pebbo, relayed, access };
}

const stored = (store: MemoryStore) => (store.value ? (JSON.parse(store.value) as Record<string, unknown>) : null);

/** `agreed`: the person has agreed to the relay before. */
async function start({ agreed = true, home = true, identity = true, language = null as string | null } = {}) {
  const own = reachable(ADDRESS, 'tok', 'Zuhause');
  const relay = new FakeRelay([own.relayed]);
  const credentials = memoryStore(
    JSON.stringify({
      ...CREDENTIALS,
      instance: 'Zuhause',
      ...(identity && { identity: own.relayed.identity }),
      ...(agreed && { relay: own.access }),
    }),
  );
  const app = await startApp({ credentials, pebbo: own.pebbo, relay, language, away: !home });
  return { ...app, ...own, relay, credentials };
}

describe('the settings', () => {
  test('are off at first, and nothing goes to a relay', async () => {
    const { relay, pebbo, credentials } = await start({ agreed: false });
    openTab(de.tabs.settings);
    expect(await screen.findByText(texts.hint)).toBeTruthy();
    expect(pebbo.calls).not.toContain('GET /relay');
    expect(relay.opened).toHaveLength(0);
    expect(stored(credentials)?.relay).toBeUndefined();
  });

  test('ask with the address before anything is stored', async () => {
    const { credentials, access, relay } = await start({ agreed: false });
    openTab(de.tabs.settings);
    await tapOnceFree(texts.on);
    await waitFor(() => expect(dialog.title).toBe(texts.agreeTitle));
    expect(dialog.text).toContain(RELAY_ADDRESS);
    await answerDialog(de.common.cancel);
    expect(stored(credentials)?.relay).toBeUndefined();

    await tapOnceFree(texts.on);
    await waitFor(() => expect(dialog.buttons).toHaveLength(2));
    await answerDialog(texts.agree);
    await waitFor(() => expect(stored(credentials)?.relay).toEqual(access));
    expect(announced).toContain(texts.isOn);
    expect(await screen.findByText(RELAY_ADDRESS)).toBeTruthy();
    // At home the relay stays unused, and the settings say so at once.
    expect(await screen.findByText(texts.home)).toBeTruthy();
    expect(relay.opened).toHaveLength(0);
  });

  test('stay off if the relay cannot be stored', async () => {
    const { credentials, relay, network } = await start({ agreed: false });
    openTab(de.tabs.settings);
    await tapOnceFree(texts.on);
    await waitFor(() => expect(dialog.title).toBe(texts.agreeTitle));
    credentials.save = () => Promise.reject(new Error('locked'));
    await answerDialog(texts.agree);
    expect(await screen.findByText(de.errors.storage)).toBeTruthy();
    network.home = false;
    fireEvent.click(button(de.settings.check));
    expect(await screen.findByText(de.errors.offline)).toBeTruthy();
    expect(relay.opened).toHaveLength(0);
  });

  test('say when the owner offers none', async () => {
    const { pebbo } = await start({ agreed: false });
    pebbo.relay = null;
    openTab(de.tabs.settings);
    await tapOnceFree(texts.on);
    expect(await screen.findByText(texts.none)).toBeTruthy();
  });

  test.each([{ address: 'ws://relay.example.org', route: 'a', access: 'b' }, { address: 'wss://relay.example.org' }])(
    'take no access that is none: %j',
    async (wrong) => {
      const { pebbo, credentials } = await start({ agreed: false });
      pebbo.relay = wrong as RelayAccess;
      dialog.title = '';
      openTab(de.tabs.settings);
      await tapOnceFree(texts.on);
      expect(await screen.findByText(de.errors.failed)).toBeTruthy();
      expect(dialog.title).toBe('');
      expect(stored(credentials)?.relay).toBeUndefined();
    },
  );

  test('need the QR code, because only it says how to recognise Pebbo', async () => {
    await start({ agreed: false, identity: false });
    openTab(de.tabs.settings);
    expect(await screen.findByText(texts.needsCode)).toBeTruthy();
    expect(screen.queryByRole('button', { name: texts.on })).toBeNull();
  });

  test('forget the relay again', async () => {
    const { credentials, relay, network } = await start({ home: false });
    openTab(de.tabs.settings);
    expect(await screen.findByText(texts.away)).toBeTruthy();
    fireEvent.click(button(texts.off));
    await waitFor(() => expect(stored(credentials)?.relay).toBeUndefined());
    expect(stored(credentials)).toMatchObject({ token: 'tok' });
    expect(relay.standing).toHaveLength(0);
    expect(announced).toContain(texts.isOff);
    const opened = relay.opened.length;
    expect(network.home).toBe(false);
    fireEvent.click(button(de.settings.check));
    expect(await screen.findByText(de.errors.offline)).toBeTruthy();
    expect(relay.opened).toHaveLength(opened);
  });

  test('show the state, in English too', async () => {
    const { relay } = await start({ language: 'en' });
    openTab(en.tabs.settings);
    expect(await screen.findByText(en.settings.relay.home)).toBeTruthy();
    expect(screen.getByText(RELAY_ADDRESS)).toBeTruthy();
    expect(relay.opened).toHaveLength(0);
  });

  test('follow a new way to the same relay, and ask about another relay', async () => {
    const { pebbo, relayed, credentials, relay, view } = await start({ agreed: false });
    view.unmount();
    const old = { ...relayed.admit('tok'), route: 'older' };
    const paired = JSON.stringify({ ...stored(credentials), relay: old });
    const fresh = memoryStore(paired);
    const second = await startApp({ credentials: fresh, pebbo, relay });
    await waitFor(() => expect(stored(fresh)?.relay).toEqual(pebbo.relay));
    second.view.unmount();

    const moved = memoryStore(paired);
    pebbo.relay = { ...old, address: 'wss://other.example.org' };
    await startApp({ credentials: moved, pebbo, relay });
    openTab(de.tabs.settings);
    expect(await screen.findByText(texts.moved('wss://other.example.org'))).toBeTruthy();
    expect(stored(moved)?.relay).toEqual(old);
    fireEvent.click(button(texts.agreeMoved));
    await waitFor(() => expect(stored(moved)?.relay).toEqual(pebbo.relay));
  });
});

describe('switched off', () => {
  test('stays off, also while a new way to the same relay is being stored', async () => {
    const { pebbo, relayed, credentials, relay, view } = await start({ agreed: false });
    view.unmount();
    const fresh = memoryStore(JSON.stringify({ ...stored(credentials), relay: { ...relayed.admit('tok'), route: 'older' } }));
    const { save } = fresh;
    const gate = later();
    fresh.save = vi.fn(async (value: string) => {
      await gate.promise;
      await save(value);
    });
    const { network } = await startApp({ credentials: fresh, pebbo, relay });
    openTab(de.tabs.settings);
    await waitFor(() => expect(fresh.save).toHaveBeenCalled());
    await tapOnceFree(texts.off);
    await gate.arrive();
    await waitFor(() => expect(stored(fresh)?.relay).toBeUndefined());
    await settle();
    expect(button(texts.on)).toBeTruthy();
    network.home = false;
    setInBackground(true);
    setInBackground(false);
    await settle();
    expect(relay.opened).toHaveLength(0);
  });

  test('says that it can be on again if the phone could not store it', async () => {
    const { credentials, network, relay } = await start();
    openTab(de.tabs.settings);
    credentials.save = () => Promise.reject(new Error('locked'));
    await tapOnceFree(texts.off);
    expect(await screen.findByText(de.errors.relayStored)).toBeTruthy();
    expect(button(texts.on)).toBeTruthy();
    network.home = false;
    setInBackground(true);
    setInBackground(false);
    await settle();
    expect(relay.opened).toHaveLength(0);
  });
});

test('whoever comes back to the app makes it look for home once', async () => {
  const { pebbo } = await start();
  await settle();
  pebbo.calls.length = 0;
  setInBackground(true);
  setInBackground(false);
  await settle();
  expect(pebbo.calls).toContain('GET /notifications');
  expect(pebbo.calls.filter((call) => call === 'GET /me')).toHaveLength(1);
});

describe('away from home', () => {
  test('chat, reminders, memories and approvals work as at home', async () => {
    const { pebbo, relayed, relay } = await start({ home: false });
    pebbo.reminders = [reminder(1, 'Blumen giessen')];
    pebbo.approvals = [approval(5)];
    setInBackground(true);
    setInBackground(false);
    type(de.chat.placeholder, 'Hoi');
    await tapOnceFree(de.chat.send);
    expect(await screen.findByText('Echo: Hoi')).toBeTruthy();
    openTab(de.tabs.reminders);
    expect(await screen.findByText('Blumen giessen')).toBeTruthy();
    openTab(de.tabs.approvals);
    await tapOnceFree('Ablehnen: Haustür aufschliessen');
    await answerDialog(de.approvals.deny);
    await waitFor(() => expect(pebbo.decided).toEqual([[5, false]]));
    expect(relayed.calls).toContain('POST /chat');
    expect(relayed.calls).toContain('POST /approvals/5');
    expect(relay.seen.join()).not.toContain('Hoi');
    openTab(de.tabs.settings);
    expect(await screen.findByText(texts.away)).toBeTruthy();
  });

  test('without the relay nothing works, and nothing but home is asked', async () => {
    const { relay } = await start({ agreed: false, home: false });
    openTab(de.tabs.settings);
    expect(await screen.findByText(de.errors.offline)).toBeTruthy();
    expect(relay.opened).toHaveLength(0);
  });

  test('says who answers if it is not the own Pebbo', async () => {
    const own = reachable(ADDRESS, 'tok', 'Zuhause');
    const other = reachable(OFFICE, 'tok', 'Büro');
    const relay = new FakeRelay([other.relayed]);
    const credentials = memoryStore(
      JSON.stringify({ ...CREDENTIALS, identity: own.relayed.identity, relay: other.access }),
    );
    await startApp({ credentials, pebbo: own.pebbo, relay, away: true });
    openTab(de.tabs.settings);
    expect((await screen.findAllByText(de.errors.relayUntrusted)).length).toBeGreaterThan(0);
    expect(other.relayed.calls).toHaveLength(0);
    expect(stored(credentials)).toMatchObject({ token: 'tok' });
  });

  test('a routine cannot be deleted from there, and the app says so', async () => {
    const { pebbo, relayed } = await start({ home: false });
    pebbo.routines = [routine(3)];
    openTab(de.tabs.reminders);
    fireEvent.click(button(de.routines.title));
    await screen.findByText('Guten Morgen');
    await tapOnceFree(`${de.routines.actions.remove}: Guten Morgen`);
    await answerDialog(de.routines.actions.remove);
    expect((await screen.findAllByText(de.errors.onlyAtHome)).length).toBeGreaterThan(0);
    expect(relayed.calls.some((call) => call.startsWith('DELETE'))).toBe(false);
    expect(pebbo.routines).toHaveLength(1);
  });
});

describe('the end of the pairing', () => {
  test('unpairing from away is confirmed by Pebbo', async () => {
    const { credentials, relayed } = await start({ home: false });
    openTab(de.tabs.settings);
    await tapOnceFree(de.settings.unpair);
    await answerDialog(de.settings.unpair);
    expect(await screen.findByText(de.pairing.title)).toBeTruthy();
    expect(relayed.calls).toContain('DELETE /me');
    expect(credentials.value).toBeNull();
    expect(announced).toContain(de.settings.unpaired);
    expect(screen.queryByText(de.notices.unpairedHereOnly)).toBeNull();
  });

  test('is said when the owner removed the phone, and the access is deleted', async () => {
    const { credentials, relayed, relay } = await start({ home: false });
    await waitFor(() => expect(relay.standing).toHaveLength(1));
    await settle();
    relayed.admitted[0]!.token = 'removed';
    relay.standing[0]!.finish('unpaired');
    setInBackground(true);
    setInBackground(false);
    expect(await screen.findByText(de.notices.ended)).toBeTruthy();
    expect(credentials.value).toBeNull();
  });

  test('is never believed from the relay itself', async () => {
    const { credentials, relay } = await start({ home: false });
    await settle();
    for (const code of [4404, 4410, 4406, 1006]) {
      relay.refuses = code;
      relay.cut();
      setInBackground(true);
      setInBackground(false);
      await settle();
    }
    expect(stored(credentials)).toMatchObject({ token: 'tok' });
    expect(screen.queryByText(de.pairing.title)).toBeNull();
  });

  test('a refusal at home is asked about over the relay before the app believes it', async () => {
    const { pebbo, relayed, credentials } = await start();
    openTab(de.tabs.settings);
    expect(await screen.findByText(texts.home)).toBeTruthy();
    // In another Wi-Fi another Pebbo has the address of the own one.
    const stranger = new FakePebbo(ADDRESS);
    stranger.status = 401;
    pebbo.fetch = stranger.fetch;
    setInBackground(true);
    setInBackground(false);
    await waitFor(() => expect(relayed.calls.length).toBeGreaterThan(0));
    await settle();
    expect(screen.queryByText(de.refused.text)).toBeNull();
    expect(stored(credentials)).toMatchObject({ token: 'tok' });
  });
});

describe('a refusal that nobody could explain', () => {
  /** At the address answers another Pebbo, and the relay cannot be reached. */
  async function refused() {
    const app = await start({ home: false });
    app.relay.reachable = false;
    app.relay.cut();
    const stranger = new FakePebbo(ADDRESS);
    stranger.status = 401;
    app.pebbo.fetch = stranger.fetch;
    app.network.home = true;
    setInBackground(true);
    setInBackground(false);
    expect(await screen.findByText(de.refused.text)).toBeTruthy();
    expect(stored(app.credentials)).toMatchObject({ token: 'tok' });
    app.relay.reachable = true;
    return app;
  }

  test('is over once the own Pebbo answers over the relay', async () => {
    const { relayed } = await refused();
    const before = relayed.calls.length;
    await tapOnceFree(de.refused.retry);
    expect(await screen.findByRole('tab', { name: new RegExp(de.tabs.settings) })).toBeTruthy();
    expect(relayed.calls.length).toBeGreaterThan(before);
  });

  test('ends the pairing once it says so', async () => {
    const { relayed, credentials } = await refused();
    relayed.admitted[0]!.token = 'removed';
    await tapOnceFree(de.refused.retry);
    expect(await screen.findByText(de.notices.ended)).toBeTruthy();
    expect(credentials.value).toBeNull();
  });
});

describe('two Pebbos', () => {
  test('each has its own way, and nothing of one goes to the other', async () => {
    const home = reachable(ADDRESS, 'tok', 'Zuhause');
    const office = reachable(OFFICE, 'office', 'Büro');
    const relay = new FakeRelay([home.relayed, office.relayed]);
    const paired = (one: ReturnType<typeof reachable>, token: string) =>
      memoryStore(
        JSON.stringify({
          ...CREDENTIALS,
          address: one.pebbo.address,
          token,
          instance: one.pebbo.instance,
          identity: one.relayed.identity,
          relay: one.access,
        }),
      );
    const [first, second] = [paired(home, 'tok'), paired(office, 'office')];
    home.pebbo.reminders = [reminder(1, 'Von zu Hause')];
    office.pebbo.reminders = [reminder(2, 'Vom Büro')];
    await startApp({
      credentials: first,
      others: [second, memoryStore(), memoryStore()],
      pebbo: home.pebbo,
      pebbos: [office.pebbo],
      relay,
      away: true,
    });
    openTab(de.tabs.reminders);
    expect(await screen.findByText('Von zu Hause')).toBeTruthy();
    fireEvent.click(button('Büro'));
    await settle();
    openTab(de.tabs.reminders);
    expect(await screen.findByText('Vom Büro')).toBeTruthy();
    expect(screen.queryByText('Von zu Hause')).toBeNull();
    expect([...home.pebbo.tokens]).toEqual(['tok']);
    expect([...office.pebbo.tokens]).toEqual(['office']);

    // The end of one leaves the other alone.
    office.relayed.admitted[0]!.token = 'removed';
    relay.cut();
    setInBackground(true);
    setInBackground(false);
    await waitFor(() => expect(second.value).toBeNull());
    expect(dialog.text).toContain(de.pebbos.ended.ended('Büro'));
    expect(stored(first)).toMatchObject({ token: 'tok' });
  });
});

test('pairing with the QR code keeps by what the phone recognises its Pebbo, typing does not', async () => {
  const identity = 'ab'.repeat(32);
  const link = `pebbo://pair?address=${ADDRESS}&code=042817&identity=${identity}`;
  const scanned = await startApp({ paired: false });
  openUrl(link);
  await tapOnceFree(de.pairing.submit);
  await waitFor(() => expect(stored(scanned.services.credentials)?.identity).toBe(identity));
  scanned.view.unmount();

  const changed = await startApp({ paired: false });
  openUrl(link);
  // Not the address of the code any more, so the fingerprint is not known to belong to it.
  await settle();
  type(de.pairing.address, '192.168.1.21');
  changed.pebbo.fetch = new FakePebbo('http://192.168.1.21:8100').fetch;
  await tapOnceFree(de.pairing.submit);
  await waitFor(() => expect(stored(changed.services.credentials)).toBeTruthy());
  expect(stored(changed.services.credentials)?.identity).toBeUndefined();
});
