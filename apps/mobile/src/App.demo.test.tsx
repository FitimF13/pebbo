// @vitest-environment jsdom
/** The demo mode in the whole app: what it says, what it leaves alone, and how it ends. */
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import {
  announced,
  answerDialog,
  button,
  CREDENTIALS,
  dialog,
  FakePebbo,
  later,
  memoryStore,
  openTab,
  openUrl,
  type PhoneOptions,
  QR,
  setInBackground,
  settle,
  startApp,
  tab,
  tapOnceFree,
  type,
  vibrations,
} from './test/phone';
import { de } from './i18n/de';
import { en } from './i18n/en';
import { POLL_MS } from './polling';

/** With the bar of the open tab. */
const leaveDemo = (label = 'Demo beenden') => fireEvent.click(screen.getAllByRole('button', { name: label })[0]!);

const READ = de.pairing.scanned;

afterEach(() => vi.useRealTimers());

/** Open the demo from the pairing screen, and count from then on what it takes from the phone. */
async function startDemo(options: PhoneOptions = {}, strings = de) {
  const app = await startApp({ paired: false, ...options });
  const { credentials, language } = app.services;
  const stores = [credentials, language].flatMap((store) => [
    vi.spyOn(store, 'load'),
    vi.spyOn(store, 'save'),
    vi.spyOn(store, 'clear'),
  ]);
  const network = vi.spyOn(globalThis, 'fetch');
  app.pebbo.calls.length = 0;
  announced.length = 0;
  fireEvent.click(button(strings.demo.start));
  await screen.findByText(strings.chat.greeting(strings.demo.person));
  await waitFor(() => expect(announced).toEqual([strings.demo.started]));
  return {
    ...app,
    /** Requests, and every use of the stores for the access and the language. */
    used: (): unknown[] => [app.pebbo.calls, network.mock.calls, ...stores.map((store): unknown[] => store.mock.calls)].flat(),
  };
}

async function say(text: string) {
  type('Nachricht an Pebbo', text);
  fireEvent.click(button('Senden'));
  await screen.findByLabelText(`Du: ${text}`);
}

describe('looking around', () => {
  test.each([
    ['de', de],
    ['en', en],
  ])('says on every tab that it is a demo, with the way out (%s)', async (language, strings) => {
    await startDemo({ language }, strings);
    for (const name of Object.values(strings.tabs)) {
      openTab(name);
      await screen.findByRole('tab', { name: tab(name), selected: true });
      // Only the open tab can be reached. The settings have a second button.
      const ways = await screen.findAllByRole('button', { name: strings.demo.leave });
      expect(ways).toHaveLength(name === strings.tabs.settings ? 2 : 1);
    }
    expect(screen.getAllByText(strings.demo.bar)).toHaveLength(5);
    expect(screen.getByText(strings.demo.chat)).toBeDefined();
    expect(screen.getByText(strings.demo.aboutData)).toBeDefined();
    // It is not connected to anything, so it does not claim to be.
    for (const text of [strings.settings.connected, strings.settings.check, strings.settings.unpair]) {
      expect(screen.queryByText(text)).toBeNull();
    }
  });

  test('keeps the examples at hand after the first message', async () => {
    await startDemo();
    await say('Hallo');
    for (const suggestion of de.chat.suggestions) {
      fireEvent.click(await screen.findByRole('button', { name: suggestion }));
      expect(screen.getByLabelText<HTMLTextAreaElement>('Nachricht an Pebbo').value).toBe(suggestion);
    }
    cleanup();
    await startApp();
    await say('Hallo');
    // A real Pebbo understands more than the examples, so they make room for the conversation.
    expect(screen.queryByRole('button', { name: de.chat.suggestions[0] })).toBeNull();
  });

  test('uses no network, no stored access and no stored language, whatever is tapped', async () => {
    const { used } = await startDemo();
    await say('Erinnere mich morgen um acht ans Paket');
    expect(
      await screen.findByLabelText('Pebbo: Beispielantwort: Klar, mach ich. Erledigt: Ich erinnere dich morgen um 8 Uhr: Paket.'),
    ).toBeDefined();
    await say('Merk dir, ich trinke Kaffee ohne Zucker');
    await say('Wie ist das Wetter?');
    expect(await screen.findByText(/In der Demo läuft kein Sprachmodell, darum/)).toBeDefined();

    openTab('Erinnerungen');
    fireEvent.click(await screen.findByRole('button', { name: 'Absagen: Paket' }));
    await answerDialog('Absagen');
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Absagen: Paket' })).toBeNull());
    fireEvent.click(button('Routinen'));
    await tapOnceFree('Pausieren: Guten Morgen');
    expect(await screen.findByRole('button', { name: 'Fortsetzen: Guten Morgen' })).toBeDefined();
    openTab('Gedächtnis');
    fireEvent.click(await screen.findByRole('button', { name: 'Löschen: Trinkt Kaffee ohne Zucker' }));
    await answerDialog('Löschen');
    await waitFor(() => expect(screen.queryByText('Trinkt Kaffee ohne Zucker')).toBeNull());

    openTab('Freigaben');
    await tapOnceFree('Freigeben: Haustür (Beispiel) aufschliessen');
    await answerDialog('Freigeben');
    expect((await screen.findByRole('alert')).textContent).toBe('Haustür (Beispiel) aufschliessen. Freigegeben und ausgeführt.');

    openTab('Einstellungen');
    fireEvent.click(await screen.findByRole('switch', { name: 'Ich bin weg' }));
    expect(await screen.findByRole('button', { name: 'In 8 Stunden selbst ausschalten' })).toBeDefined();
    fireEvent.click(await screen.findByText('English'));
    expect(await screen.findByText(en.demo.languageHint)).toBeDefined();
    setInBackground(true);
    setInBackground(false);
    leaveDemo('Leave demo');
    await settle();
    expect(used()).toEqual([]);
  });

  test('the made-up approval can be tried again after leaving', async () => {
    await startDemo();
    openTab('Freigaben');
    await tapOnceFree('Ablehnen: Haustür (Beispiel) aufschliessen');
    await answerDialog('Ablehnen');
    expect((await screen.findByRole('alert')).textContent).toMatch(/Abgelehnt/);
    leaveDemo();
    fireEvent.click(await screen.findByRole('button', { name: de.demo.start }));
    await screen.findByText('Hoi Testperson!');
    openTab('Freigaben');
    expect(await screen.findByRole('button', { name: 'Freigeben: Haustür (Beispiel) aufschliessen' })).toBeDefined();
  });

  test('a reminder becomes due and is gone once seen', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await startDemo();
    announced.length = 0;
    await act(() => vi.advanceTimersByTimeAsync(POLL_MS));
    expect(announced).toEqual(['Erinnerung: Ein Glas Wasser trinken']);
    fireEvent.click(screen.getAllByRole('button', { name: 'Gesehen' })[0]!);
    await act(() => vi.advanceTimersByTimeAsync(POLL_MS));
    expect(screen.queryByRole('button', { name: 'Gesehen' })).toBeNull();
    expect(announced).toHaveLength(1);
  });
});

describe('leaving', () => {
  test('goes back to pairing, says so, and forgets everything', async () => {
    await startDemo();
    await say('Merk dir, ich trinke Kaffee ohne Zucker');
    openTab('Einstellungen');
    fireEvent.click(await screen.findByText('English'));
    announced.length = 0;
    fireEvent.click(screen.getAllByRole('button', { name: 'Leave demo' }).at(-1)!);
    // The language chosen in the demo was the demo's own.
    expect(await screen.findByText('Hoi! Ich bin Pebbo.')).toBeDefined();
    expect(announced).toEqual([de.demo.left]);

    fireEvent.click(button(de.demo.start));
    await screen.findByText('Hoi Testperson!');
    expect(screen.queryByLabelText(/^Du: /)).toBeNull();
    openTab('Gedächtnis');
    expect(await screen.findByText('Mag Pfefferminztee')).toBeDefined();
    expect(screen.queryByText('Trinkt Kaffee ohne Zucker')).toBeNull();
  });

  test('a restart ends the demo', async () => {
    const { services } = await startDemo();
    cleanup();
    await startApp({ credentials: services.credentials as ReturnType<typeof memoryStore> });
    expect(screen.getByText('Hoi! Ich bin Pebbo.')).toBeDefined();
    expect(screen.queryByText(de.demo.bar)).toBeNull();
  });

  test('a stored pairing that could not be read is still there afterwards', async () => {
    const stored = JSON.stringify(CREDENTIALS);
    const credentials = memoryStore(stored);
    const load = credentials.load;
    credentials.load = () => Promise.reject(new Error('locked'));
    await startDemo({ credentials });
    await say('Merk dir, ich trinke Kaffee ohne Zucker');
    leaveDemo();
    // The reason for being at pairing was said before the demo. It is not said again.
    expect(announced.at(-1)).toBe(de.demo.left);
    expect(credentials.value).toBe(stored);

    cleanup();
    credentials.load = load;
    await startApp({ credentials });
    expect(await screen.findByText('Hoi Sara!')).toBeDefined();
    expect(credentials.value).toBe(stored);
  });

  test('a paired phone is not offered the demo', async () => {
    await startApp();
    expect(screen.queryByRole('button', { name: de.demo.start })).toBeNull();
    expect(screen.queryByText(de.demo.bar)).toBeNull();
  });
});

describe('between the demo and a real Pebbo', () => {
  test('a QR code leads from the demo to pairing', async () => {
    const { used, services } = await startDemo();
    openTab('Gedächtnis');
    fireEvent.click(await screen.findByRole('button', { name: 'Löschen: Mag Pfefferminztee' }));
    announced.length = 0;
    openUrl(QR);
    expect(screen.getByLabelText<HTMLInputElement>('Code').value).toBe('042817');
    // One sentence, so that nothing interrupts it.
    expect(announced).toEqual([READ]);
    // The question of the demo is still open. Its answer must not be heard any more.
    expect(dialog.text).toBe('Mag Pfefferminztee');
    await answerDialog('Löschen');
    await settle();
    expect(announced).toEqual([READ]);
    expect(used()).toEqual([]);

    fireEvent.click(button('Koppeln'));
    expect(await screen.findByText('Hoi Sara!')).toBeDefined();
    expect(JSON.parse(services.credentials.value ?? '')).toMatchObject({ token: 'tok' });
    expect(screen.queryByText(de.demo.bar)).toBeNull();
  });

  test('a QR code that cannot be used ends the demo too, and says why', async () => {
    const { used } = await startDemo();
    announced.length = 0;
    openUrl('pebbo://pair?address=https://pebbo.example.org&code=042817');
    expect(screen.getByRole('alert').textContent).toBe(de.notices.linkPublic);
    expect(announced).toEqual([de.notices.linkPublic]);
    expect(used()).toEqual([]);
  });

  test('cannot be opened while the phone is being paired', async () => {
    const { pebbo } = await startApp({ paired: false });
    const answer = later();
    pebbo.gate = answer.promise;
    type('Adresse von Pebbo', '192.168.1.20');
    type('Code', '042817');
    fireEvent.click(button('Koppeln'));
    expect(button(de.demo.start).getAttribute('aria-disabled')).toBe('true');
    fireEvent.click(button(de.demo.start));
    await answer.arrive();
    expect(await screen.findByText('Hoi Sara!')).toBeDefined();
    expect(screen.queryByText(de.demo.bar)).toBeNull();
  });

  test('hears nothing of a pairing that began in the same moment and failed', async () => {
    const { pebbo, services } = await startApp({ paired: false });
    const answer = later();
    pebbo.gate = answer.promise;
    type('Adresse von Pebbo', '192.168.1.20');
    type('Code', '111111');
    act(() => {
      button('Koppeln').click();
      button(de.demo.start).click();
    });
    await waitFor(() => expect(announced).toEqual([de.demo.started]));
    expect(pebbo.calls).toEqual(['POST /pair']);
    await answer.arrive();
    await settle();
    expect(screen.getByText('Hoi Testperson!')).toBeDefined();
    expect(announced).toEqual([de.demo.started]);
    expect(vibrations).toEqual([]);
    expect(services.credentials.value).toBeNull();
  });

  test('does not come back after a pairing that began in the same moment', async () => {
    const { pebbo } = await startApp({ paired: false });
    type('Adresse von Pebbo', '192.168.1.20');
    type('Code', '042817');
    act(() => {
      button('Koppeln').click();
      button(de.demo.start).click();
    });
    await screen.findByText('Hoi Sara!');
    openTab('Einstellungen');
    fireEvent.click(button('Entkoppeln'));
    await answerDialog('Entkoppeln');
    expect(await screen.findByText('Hoi! Ich bin Pebbo.')).toBeDefined();
    expect(pebbo.calls).toContain('DELETE /me');
    expect(screen.queryByText(de.demo.bar)).toBeNull();
  });

  test.each([
    ['answer', () => Response.json({ answer: 'Zu spät', emotion: 'happy', actions: [] })],
    ['refusal', () => new Response('{}', { status: 401 })],
  ])('a late %s of the pairing before does not reach the demo', async (_, reply) => {
    const pebbo = new FakePebbo();
    const late = later<Response>();
    pebbo.chat = () => late.promise;
    await startApp({ pebbo });
    await say('Hallo');
    await waitFor(() => expect(pebbo.calls).toContain('POST /chat'));
    openTab('Einstellungen');
    fireEvent.click(button('Entkoppeln'));
    await answerDialog('Entkoppeln');
    fireEvent.click(await screen.findByRole('button', { name: de.demo.start }));
    await screen.findByText('Hoi Testperson!');
    await waitFor(() => expect(announced.at(-1)).toBe(de.demo.started));
    const before = { said: [...announced], vibrated: [...vibrations], calls: [...pebbo.calls] };
    await late.arrive(reply());
    await settle();
    expect(screen.getByText('Hoi Testperson!')).toBeDefined();
    expect(screen.queryByText('Zu spät')).toBeNull();
    expect({ said: announced, vibrated: vibrations, calls: pebbo.calls }).toEqual({
      said: before.said,
      vibrated: before.vibrated,
      calls: before.calls,
    });
  });
});

// VoiceOver and TalkBack themselves need a phone, see "Checks on a device" in docs/phone.md.
describe('what is said on the way back to pairing', () => {
  test('after signing out: once, and not again after the demo', async () => {
    await startApp();
    openTab('Einstellungen');
    fireEvent.click(button('Entkoppeln'));
    await answerDialog('Entkoppeln');
    await screen.findByText('Hoi! Ich bin Pebbo.');
    await settle();
    expect(announced).toEqual([de.settings.unpaired]);
    fireEvent.click(button(de.demo.start));
    await screen.findByText('Hoi Testperson!');
    await waitFor(() => expect(announced.at(-1)).toBe(de.demo.started));
    leaveDemo();
    await settle();
    expect(announced).toEqual([de.settings.unpaired, de.demo.started, de.demo.left]);
  });

  test.each([
    ['the phone was removed', 401, de.notices.removed],
    ['Pebbo did not hear of it', 500, de.notices.unpairedHereOnly],
  ])('when %s: the reason, once, and after the demo it is only shown', async (_, status, reason) => {
    const { pebbo } = await startApp();
    openTab('Einstellungen');
    await screen.findByLabelText('Status: Verbunden');
    pebbo.status = status;
    if (status === 401) fireEvent.click(button('Verbindung prüfen'));
    else {
      fireEvent.click(button('Entkoppeln'));
      await answerDialog('Entkoppeln');
    }
    expect((await screen.findByRole('alert')).textContent).toBe(reason);
    await settle();
    expect(announced).toEqual([reason]);
    fireEvent.click(button(de.demo.start));
    await screen.findByText('Hoi Testperson!');
    await waitFor(() => expect(announced.at(-1)).toBe(de.demo.started));
    leaveDemo();
    await settle();
    // Still there to read, because it can say what is left to do.
    expect(screen.getByRole('alert').textContent).toBe(reason);
    expect(announced).toEqual([reason, de.demo.started, de.demo.left]);
  });
});
