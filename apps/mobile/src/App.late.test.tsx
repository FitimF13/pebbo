// @vitest-environment jsdom
/** Answers that arrive after the language changed, the session ended or a newer answer came. */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import {
  announced,
  answerDialog,
  CREDENTIALS,
  dialog,
  FakePebbo,
  later,
  memoryStore,
  openUrl,
  setInBackground,
  setPhoneLanguage,
  startApp,
  vibrations,
} from './test/phone';

const button = (name: string) => screen.getByRole('button', { name });
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const openTab = (name: string) => fireEvent.click(screen.getByRole('tab', { name: new RegExp(`^${name}`) }));

const QR = 'pebbo://pair?address=http://192.168.1.20:8100&code=042817';
const WRONG_QR = 'pebbo://pair?address=http://192.168.1.20:8100&code=111111';
const REMOVED = 'Dieses Handy wurde im Kontrollzentrum entkoppelt. Kopple es neu, um weiter mit Pebbo zu chatten.';
const READ = 'Der QR-Code ist gelesen. Prüf den Namen und tipp auf «Koppeln».';
const UNREACHABLE = 'Pebbo ist gerade nicht erreichbar. Bist du im gleichen WLAN wie Pebbo?';
const PAIRED = 'Gekoppelt. Hoi Sara!';

const reminder = (id: number, text: string) => ({ id, person_id: 2, text, due_at: 4_000_000_000, due_text: 'später' });
const memory = (id: number, text: string) => ({
  id,
  person_id: 2,
  kind: 'fact' as const,
  text,
  source: 'learned',
  created_at: 0,
});
const due = (id: number, text: string) => ({ id, kind: 'reminder' as const, text, due_at: Date.now() / 1000, due_text: 'jetzt' });

/** Hold back every answer from here on. */
function hold(pebbo: FakePebbo) {
  const gate = later();
  pebbo.gate = gate.promise;
  return gate;
}

/** Answer new requests at once again. Those held back stay so. */
function answerAtOnce(pebbo: FakePebbo) {
  pebbo.gate = undefined;
}

/** Let everything that has arrived take effect, before checking that nothing happened. */
const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));

/** Leave the app and come back, which asks for due reminders at once. */
async function comeBack() {
  setInBackground(true);
  setInBackground(false);
  await settle();
}

async function unpairNow() {
  openTab('Einstellungen');
  fireEvent.click(button('Entkoppeln'));
  await answerDialog('Entkoppeln');
}

async function pairAgain(pebbo: FakePebbo) {
  pebbo.token = 'new';
  openUrl(QR);
  fireEvent.click(button('Koppeln'));
  await screen.findByText('Hoi Sara!');
}

describe('the language changes while an answer is on its way', () => {
  test.each([
    ['German to English', 'de-CH', 'en-GB', 'Koppeln', 'Pairing …', 'Paired. Hi Sara!', 'Hi Sara!'],
    ['English to German', 'en-GB', 'de-CH', 'Pair', 'Wird gekoppelt …', PAIRED, 'Hoi Sara!'],
  ])('pairing, %s', async (_, before, after, pair, busy, said, greeting) => {
    const { pebbo } = await startApp({ paired: false });
    setPhoneLanguage(before);
    openUrl(QR);
    announced.length = 0;
    const answer = hold(pebbo);
    fireEvent.click(button(pair));
    setPhoneLanguage(after);
    expect(button(busy).getAttribute('aria-disabled')).toBe('true');
    fireEvent.click(button(busy));
    await answer.arrive();
    expect(await screen.findByText(greeting)).toBeDefined();
    expect(announced).toEqual([said]);
    expect(pebbo.calls.filter((call) => call === 'POST /pair')).toHaveLength(1);
  });

  test.each([
    ['a wrong code', WRONG_QR, false, 'This code is wrong or has expired. Create a new one in the control centre.'],
    ['no connection', QR, true, 'Pebbo cannot be reached right now. Are you on the same Wi-Fi as Pebbo?'],
  ])('pairing that fails with %s', async (_, qr, offline, message) => {
    const { pebbo } = await startApp({ paired: false });
    openUrl(qr);
    announced.length = 0;
    const answer = hold(pebbo);
    fireEvent.click(button('Koppeln'));
    setPhoneLanguage('en-GB');
    pebbo.offline = offline;
    await answer.arrive();
    expect((await screen.findByRole('alert')).textContent).toBe(message);
    expect(announced).toEqual([message]);
    expect(button('Pair').getAttribute('aria-disabled')).not.toBe('true');
  });

  test('pairing whose access cannot be stored', async () => {
    const saved = later();
    const credentials = { ...memoryStore(), save: () => saved.promise.then(() => Promise.reject(new Error('locked'))) };
    await startApp({ paired: false, credentials });
    openUrl(QR);
    announced.length = 0;
    fireEvent.click(button('Koppeln'));
    setPhoneLanguage('en-GB');
    await saved.arrive();
    const message = 'The phone could not store its access securely.';
    expect((await screen.findByRole('alert')).textContent).toBe(message);
    expect(announced).toEqual([message]);
  });

  test.each([
    ['German to English', 'de', 'Nachricht an Pebbo', 'Senden', 'en-GB', 'Done', 'You'],
    ['English to German', 'en', 'Message to Pebbo', 'Send', 'de-CH', 'Erledigt', 'Du'],
  ])('an answer in the chat, %s', async (_, before, input, send, after, done, me) => {
    const pebbo = new FakePebbo();
    pebbo.chat = () => ({ answer: 'Gern!', emotion: 'happy', actions: ['Hab ich mir gemerkt: Mag Tee.'] });
    await startApp({ pebbo });
    setPhoneLanguage(before);
    type(input, 'Ich mag Tee');
    const answer = hold(pebbo);
    fireEvent.click(button(send));
    setPhoneLanguage(after);
    await answer.arrive();
    // Pebbo's own words stay as they are.
    expect(await screen.findByLabelText(`Pebbo: Gern! ${done}: Hab ich mir gemerkt: Mag Tee.`)).toBeDefined();
    expect(screen.getByLabelText(`${me}: Ich mag Tee`)).toBeDefined();
    expect(announced).toEqual([`Pebbo: Gern!\n${done}: Hab ich mir gemerkt: Mag Tee.`]);
  });

  test('a message that was not answered', async () => {
    const { pebbo } = await startApp();
    type('Nachricht an Pebbo', 'Hallo');
    const answer = hold(pebbo);
    fireEvent.click(button('Senden'));
    setPhoneLanguage('en-GB');
    pebbo.status = 503;
    await answer.arrive();
    const message = 'Pebbo cannot think right now. Check on the computer whether its language model is running.';
    expect(await screen.findByText(message)).toBeDefined();
    expect(announced).toEqual([message]);
  });

  test.each([
    ['reminder', 'Erinnerungen', 'Absagen', 'Nothing open', 'Reminder cancelled'],
    ['memory', 'Gedächtnis', 'Löschen', 'Nothing remembered yet', 'Entry deleted'],
  ])('removing a %s, from another tab and during a refresh', async (_, tab, remove, empty, said) => {
    const pebbo = new FakePebbo();
    pebbo.reminders = [reminder(1, 'Paket abholen')];
    pebbo.memories = [memory(1, 'Paket abholen')];
    await startApp({ pebbo });
    openTab(tab);
    await screen.findByText('Paket abholen');
    openTab('Chat');
    const answers = hold(pebbo);
    // Coming back refreshes the list, and the entry goes while that is under way.
    openTab(tab);
    fireEvent.click(button(`${remove}: Paket abholen`));
    await answerDialog(remove);
    openTab('Einstellungen');
    fireEvent.click(screen.getByText('English'));
    await answers.arrive();
    await waitFor(() => expect(screen.queryByText('Paket abholen')).toBeNull());
    await waitFor(() => expect(announced).toEqual([said]));
    openTab(tab === 'Erinnerungen' ? 'Reminders' : 'Memory');
    expect(await screen.findByText(empty)).toBeDefined();
    expect(announced).toEqual([said]);
  });

  test('a removal that failed', async () => {
    const pebbo = new FakePebbo();
    pebbo.reminders = [reminder(1, 'Paket abholen')];
    await startApp({ pebbo });
    openTab('Erinnerungen');
    fireEvent.click(await screen.findByRole('button', { name: 'Absagen: Paket abholen' }));
    const answer = hold(pebbo);
    await answerDialog('Absagen');
    setPhoneLanguage('en-GB');
    pebbo.status = 500;
    await answer.arrive();
    expect(await screen.findByText('That did not work. You are seeing the last known state.')).toBeDefined();
    expect(screen.getByText('Paket abholen')).toBeDefined();
    expect(announced).toEqual(['That did not work.']);
  });

  test.each([
    ['German to English', 'de-CH', 'en-GB', 'Reminder', 'Erinnerung'],
    ['English to German', 'en-GB', 'de-CH', 'Erinnerung', 'Reminder'],
  ])('a due reminder, %s', async (_, before, after, title, former) => {
    const { pebbo } = await startApp();
    setPhoneLanguage(before);
    const answer = hold(pebbo);
    await comeBack();
    setPhoneLanguage(after);
    pebbo.notifications = [due(4, 'Tee trinken')];
    await answer.arrive();
    await settle();
    // The person's own words stay as they are.
    expect(screen.getAllByText('Tee trinken').length).toBeGreaterThan(0);
    expect(screen.getAllByRole('heading', { name: title }).length).toBeGreaterThan(0);
    expect(screen.queryByRole('heading', { name: former })).toBeNull();
    await comeBack();
    expect(announced).toEqual([`${title}: Tee trinken`]);
    expect(vibrations).toEqual(['warning']);
  });

  test.each([
    ['from automatic to English', null, 'Einstellungen', 'Entkoppeln', 'English', 'Phone unpaired', 'Hi! I am Pebbo.'],
    ['from English to automatic', 'en', 'Settings', 'Unpair', 'Automatic', 'Handy entkoppelt', 'Hoi! Ich bin Pebbo.'],
  ])('unpairing, %s', async (_, language, settings, unpair, choice, said, title) => {
    const { pebbo } = await startApp({ language });
    openTab(settings);
    fireEvent.click(button(unpair));
    const answer = hold(pebbo);
    await answerDialog(unpair);
    fireEvent.click(screen.getByText(choice));
    await answer.arrive();
    expect(await screen.findByText(title)).toBeDefined();
    await waitFor(() => expect(announced).toEqual([said]));
    expect(screen.queryByRole('alert')).toBeNull();
  });

  test('unpairing without Pebbo', async () => {
    const { pebbo } = await startApp();
    openTab('Einstellungen');
    fireEvent.click(button('Entkoppeln'));
    const answer = hold(pebbo);
    await answerDialog('Entkoppeln');
    setPhoneLanguage('en-GB');
    pebbo.offline = true;
    await answer.arrive();
    const notice = (await screen.findByRole('alert')).textContent;
    expect(notice).toMatch(/^The phone has deleted its access, but Pebbo could not be reached/);
    expect(announced).toEqual([notice]);
  });
});

describe('answers to a session that has ended', () => {
  test.each([
    ['answers', undefined],
    ['errors', 500],
    ['refusals', 401],
  ])('late %s neither show nor say anything in the next one', async (_, status) => {
    const pebbo = new FakePebbo();
    pebbo.reminders = [reminder(1, 'Altes Paket')];
    const { services } = await startApp({ pebbo });
    openTab('Erinnerungen');
    await screen.findByText('Altes Paket');
    const late = hold(pebbo);
    fireEvent.click(button('Absagen: Altes Paket'));
    await answerDialog('Absagen');
    openTab('Gedächtnis');
    openTab('Chat');
    type('Nachricht an Pebbo', 'Alte Frage');
    fireEvent.click(button('Senden'));
    // Asks for due reminders once more.
    setInBackground(true);
    setInBackground(false);
    answerAtOnce(pebbo);
    pebbo.reminders = [];
    await unpairNow();
    await screen.findByText('Hoi! Ich bin Pebbo.');
    await pairAgain(pebbo);
    // The new pairing asks for due reminders at once. Its own answer must not be the refusal below.
    await settle();
    const vibrated = [...vibrations];

    pebbo.status = status;
    pebbo.memories = [memory(1, 'Alte Notiz')];
    pebbo.notifications = [due(1, 'Alte Erinnerung')];
    await late.arrive();
    await settle();

    expect(screen.queryByText(/Alt/)).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByText('Hoi Sara!')).toBeDefined();
    expect(announced).toEqual(['Handy entkoppelt', READ, PAIRED]);
    expect(vibrations).toEqual(vibrated);
    expect(JSON.parse(services.credentials.value ?? '')).toMatchObject({ token: 'new' });
  });

  test('a question about unpairing that stayed open does not end the next one', async () => {
    const { pebbo, services } = await startApp();
    openTab('Einstellungen');
    await screen.findByLabelText('Status: Verbunden');
    fireEvent.click(button('Entkoppeln'));
    // Meanwhile the owner removes the phone in the control centre.
    pebbo.status = 401;
    fireEvent.click(button('Verbindung prüfen'));
    expect((await screen.findByRole('alert')).textContent).toBe(REMOVED);
    const stale = [...dialog.buttons];
    const confirm = () => {
      dialog.buttons = stale;
      return answerDialog('Entkoppeln');
    };

    await confirm();
    await settle();
    expect(screen.getByRole('alert').textContent).toBe(REMOVED);
    expect(announced).toEqual([REMOVED]);

    pebbo.status = undefined;
    await pairAgain(pebbo);
    await confirm();
    await settle();
    expect(screen.getByText('Hoi Sara!')).toBeDefined();
    expect(announced).toEqual([REMOVED, READ, PAIRED]);
    expect(JSON.parse(services.credentials.value ?? '')).toMatchObject({ token: 'new' });
  });

  test('several refusals at once say only once that the phone was removed', async () => {
    const { pebbo } = await startApp();
    const late = hold(pebbo);
    openTab('Erinnerungen');
    openTab('Gedächtnis');
    openTab('Einstellungen');
    pebbo.status = 401;
    setPhoneLanguage('en-GB');
    await late.arrive();
    await settle();
    const notice = (await screen.findByRole('alert')).textContent;
    expect(notice).toMatch(/^This phone was unpaired in the control centre/);
    expect(announced).toEqual([notice]);
  });

  describe('while an unpairing fails because the phone cannot delete its access', () => {
    const FAILED = 'Das hat nicht geklappt.';

    /** Confirm the unpairing. It waits for the phone's storage, which then refuses. */
    async function startUnpairing(offline: boolean) {
      const cleared = later();
      const credentials = {
        ...memoryStore(JSON.stringify(CREDENTIALS)),
        clear: () => cleared.promise.then(() => Promise.reject(new Error('locked'))),
      };
      const pebbo = new FakePebbo();
      const reply = later<object>();
      pebbo.chat = () => reply.promise;
      await startApp({ credentials, pebbo });
      type('Nachricht an Pebbo', 'Hallo');
      fireEvent.click(button('Senden'));
      await waitFor(() => expect(pebbo.calls).toContain('POST /chat'));
      openTab('Einstellungen');
      await screen.findByLabelText('Status: Verbunden');
      pebbo.offline = offline;
      fireEvent.click(button('Entkoppeln'));
      await answerDialog('Entkoppeln');
      await settle();
      pebbo.offline = false;
      return { pebbo, reply, cleared };
    }

    test('a due reminder is said by the next question, once, if Pebbo did not hear of the unpairing', async () => {
      const { pebbo, cleared } = await startUnpairing(true);
      pebbo.notifications = [due(4, 'Tee trinken')];
      await comeBack();
      await cleared.arrive();
      expect((await screen.findByRole('alert')).textContent).toBe(FAILED);
      expect(announced).toEqual([FAILED]);
      await comeBack();
      expect(screen.getAllByText('Tee trinken').length).toBeGreaterThan(0);
      await comeBack();
      expect(announced).toEqual([FAILED, 'Erinnerung: Tee trinken']);
      expect(vibrations).toEqual(['warning']);
    });

    test.each([
      ['is shown and said by the next question if it lasts', true],
      ['leaves no trace if it is over by then', false],
    ])('a lost connection while asking for due reminders %s', async (_, lasts) => {
      const { pebbo, reply, cleared } = await startUnpairing(true);
      // Until then the chat shows that Pebbo is thinking, not whether it can be reached.
      await reply.arrive({ answer: 'Hoi zurück!', emotion: 'happy', actions: [] });
      pebbo.offline = true;
      await comeBack();
      await cleared.arrive();
      expect((await screen.findByRole('alert')).textContent).toBe(FAILED);
      expect(screen.queryByText('Nicht erreichbar')).toBeNull();
      expect(announced).toEqual([FAILED]);
      pebbo.offline = lasts;
      await comeBack();
      await comeBack();
      expect(screen.queryAllByText('Nicht erreichbar')).toHaveLength(lasts ? 1 : 0);
      expect(announced).toEqual(lasts ? [FAILED, UNREACHABLE] : [FAILED]);
    });

    test('an answer in the chat is shown, but not said later either', async () => {
      const { reply, cleared } = await startUnpairing(true);
      await reply.arrive({ answer: 'Hoi zurück!', emotion: 'happy', actions: [] });
      await settle();
      await cleared.arrive();
      await screen.findByRole('alert');
      await comeBack();
      expect(screen.getByText('Hoi zurück!')).toBeDefined();
      expect(announced).toEqual([FAILED]);
    });

    test('the phone counts as removed if Pebbo did hear of the unpairing', async () => {
      const { pebbo, cleared } = await startUnpairing(false);
      pebbo.notifications = [due(4, 'Tee trinken')];
      await comeBack();
      await cleared.arrive();
      expect((await screen.findByRole('alert')).textContent).toBe(FAILED);
      await comeBack();
      expect(screen.getByRole('alert').textContent).toBe(REMOVED);
      expect(screen.queryByText('Tee trinken')).toBeNull();
      expect(announced).toEqual([FAILED, REMOVED]);
      expect(vibrations).toEqual([]);
    });
  });
});

describe('answers that a newer one has overtaken', () => {
  test.each([
    ['error', true],
    ['list', false],
  ])('a late %s from before the app was in the background changes nothing', async (_, offline) => {
    const pebbo = new FakePebbo();
    const late = hold(pebbo);
    await startApp({ pebbo });
    setInBackground(true);
    answerAtOnce(pebbo);
    pebbo.notifications = [due(4, 'Tee trinken')];
    setInBackground(false);
    expect((await screen.findAllByText('Tee trinken')).length).toBeGreaterThan(0);
    pebbo.offline = offline;
    pebbo.notifications = [];
    await late.arrive();
    await settle();
    expect(screen.getByText('Hoi Sara!')).toBeDefined();
    expect(screen.getAllByText('Tee trinken').length).toBeGreaterThan(0);
    expect(announced).toEqual(['Erinnerung: Tee trinken']);
  });

  const OTHER_ADDRESS = 'http://192.168.1.21:8100';
  const WRONG_CODE = 'Dieser Code stimmt nicht oder ist abgelaufen. Erstelle im Kontrollzentrum einen neuen.';

  test.each([
    ['scanned', () => openUrl(WRONG_QR), [READ, READ]],
    [
      'typed',
      () => {
        type('Adresse von Pebbo', '192.168.1.20');
        type('Code', '111111');
      },
      [READ],
    ],
  ])('a code that was %s and is scanned again during the attempt still gets its error', async (_, enter, read) => {
    const { pebbo } = await startApp({ paired: false });
    enter();
    const late = hold(pebbo);
    fireEvent.click(button('Koppeln'));
    openUrl(WRONG_QR);
    await late.arrive();
    expect((await screen.findByRole('alert')).textContent).toBe(WRONG_CODE);
    expect(announced).toEqual([...read, WRONG_CODE]);
    expect(vibrations).toEqual(['error']);
    expect(button('Koppeln').getAttribute('aria-disabled')).not.toBe('true');
  });

  test.each([
    ['code', QR, '192.168.1.20', '042817'],
    ['address', `pebbo://pair?address=${OTHER_ADDRESS}&code=111111`, '192.168.1.21', '111111'],
  ])('another %s scanned during an attempt is not blamed for it', async (_, qr, host, code) => {
    const { pebbo } = await startApp({ paired: false });
    openUrl(WRONG_QR);
    const late = hold(pebbo);
    fireEvent.click(button('Koppeln'));
    openUrl(qr);
    answerAtOnce(pebbo);
    await late.arrive();
    await waitFor(() => expect(button('Koppeln').getAttribute('aria-disabled')).not.toBe('true'));
    await settle();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(announced).toEqual([READ, READ]);
    expect(vibrations).toEqual([]);
    expect(screen.getByLabelText<HTMLInputElement>('Adresse von Pebbo').value).toBe(`http://${host}:8100`);
    expect(screen.getByLabelText<HTMLInputElement>('Code').value).toBe(code);
  });

  test('the code scanned during a failed attempt pairs with the next tap', async () => {
    const { pebbo } = await startApp({ paired: false });
    openUrl(WRONG_QR);
    const late = hold(pebbo);
    fireEvent.click(button('Koppeln'));
    openUrl(QR);
    answerAtOnce(pebbo);
    await late.arrive();
    await waitFor(() => expect(button('Koppeln').getAttribute('aria-disabled')).not.toBe('true'));
    fireEvent.click(button('Koppeln'));
    expect(await screen.findByText('Hoi Sara!')).toBeDefined();
    expect(announced).toEqual([READ, READ, PAIRED]);
  });
});

describe('coming back to a tab', () => {
  test('keeps the last status until the refresh has its result, in the current language', async () => {
    const { pebbo } = await startApp();
    openTab('Einstellungen');
    await screen.findByLabelText('Status: Verbunden');
    openTab('Chat');
    const failing = hold(pebbo);
    openTab('Einstellungen');
    expect(screen.getByLabelText('Status: Verbunden')).toBeDefined();
    expect(button('Verbindung prüfen').getAttribute('aria-disabled')).toBe('true');
    openTab('Chat');
    setPhoneLanguage('en-GB');
    pebbo.offline = true;
    await failing.arrive();
    const offline = 'Pebbo cannot be reached right now. Are you on the same Wi-Fi as Pebbo?';
    expect(await screen.findByLabelText('Status: Not connected')).toBeDefined();
    expect(announced).toEqual([offline]);

    pebbo.offline = false;
    const working = hold(pebbo);
    openTab('Settings');
    expect(screen.getByLabelText('Status: Not connected')).toBeDefined();
    expect(screen.getByText(offline)).toBeDefined();
    await working.arrive();
    expect(await screen.findByLabelText('Status: Connected')).toBeDefined();
    expect(screen.queryByText(offline)).toBeNull();
    // Nobody asked for this check, so its good result is not read out.
    expect(announced).toEqual([offline]);
  });

  test('says the result of a check someone asked for once, also from another tab', async () => {
    const { pebbo } = await startApp();
    openTab('Einstellungen');
    await screen.findByLabelText('Status: Verbunden');
    const answer = hold(pebbo);
    fireEvent.click(button('Verbindung prüfen'));
    openTab('Chat');
    setPhoneLanguage('en-GB');
    openTab('Settings');
    expect(screen.getByLabelText('Status: Connecting …')).toBeDefined();
    await answer.arrive();
    expect(await screen.findByLabelText('Status: Connected')).toBeDefined();
    expect(announced).toEqual(['Connected']);
  });
});
