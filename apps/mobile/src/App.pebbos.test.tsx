// @vitest-environment jsdom
/** Several Pebbos on one phone (decision 170): nothing of one may show, count or stop at another. */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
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
  setInBackground,
  settle,
  startApp,
  tapOnceFree,
  type,
  type PhoneOptions,
} from './test/phone';
import { de } from './i18n/de';
import { en } from './i18n/en';

const OFFICE = 'http://192.168.1.30:8100';
const OFFICE_QR = `pebbo://pair?address=${OFFICE}&code=042817`;
const HOME_ACCESS = JSON.stringify({ ...CREDENTIALS, instance: 'Zuhause' });
const OFFICE_ACCESS = JSON.stringify({ ...CREDENTIALS, address: OFFICE, token: 'office', instance: 'Büro' });
const APPROVE = 'Freigeben: Haustür aufschliessen';

const reminder = (id: number, text: string) => ({ id, person_id: 2, text, due_at: 4_000_000_000, due_text: 'später' });
const memory = (id: number, text: string) => ({ id, person_id: 2, kind: 'fact' as const, text, source: 'learned', created_at: 0 });
const due = (id: number, text: string) => ({ id, kind: 'reminder' as const, text, due_at: Date.now() / 1000, due_text: 'jetzt' });

function named(address: string, instance: string, token: string): FakePebbo {
  return Object.assign(new FakePebbo(address), { instance, token });
}

/** A phone that is paired with a Pebbo at home, which it shows, and one at the office. */
async function startBoth(options: PhoneOptions = {}, prepare?: (home: FakePebbo, office: FakePebbo) => void) {
  const home = named(ADDRESS, 'Zuhause', 'tok');
  const office = named(OFFICE, 'Büro', 'office');
  prepare?.(home, office);
  const { services, view } = await startApp({
    credentials: memoryStore(HOME_ACCESS),
    others: [memoryStore(OFFICE_ACCESS), memoryStore(), memoryStore()],
    pebbo: home,
    pebbos: [office],
    ...options,
  });
  return { home, office, services, view };
}

/** The bar at the bottom of the open tab. In the settings there is no other button with such a name. */
const show = async (name: string) => {
  fireEvent.click(button(name));
  await settle();
};
const title = () => screen.getAllByRole('heading')[0]?.textContent;
const stored = (store: { value: string | null } | undefined) => JSON.parse(store?.value ?? 'null') as object | null;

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

describe('pairing another Pebbo', () => {
  test('keeps the pairing of an earlier version, and each its own access', async () => {
    const home = named(ADDRESS, 'Zuhause', 'tok');
    const office = named(OFFICE, 'Büro', 'office');
    const others = [memoryStore(), memoryStore(), memoryStore()];
    // The stored access of an earlier version has no name.
    const { services } = await startApp({ pebbo: home, pebbos: [office], others });
    expect(screen.getByText('Hoi Sara!')).toBeDefined();
    expect(screen.queryByRole('button', { name: 'Zuhause' })).toBeNull();

    openTab('Einstellungen');
    expect(await screen.findByText('Zuhause')).toBeDefined();
    fireEvent.click(button(de.pebbos.add));
    type('Adresse von Pebbo', '192.168.1.30');
    type('Code', '042817');
    fireEvent.click(button('Koppeln'));
    await screen.findByText('Hoi Sara!');

    expect(title()).toBe('Büro');
    expect(button('Büro')).toBeDefined();
    expect(button('Zuhause')).toBeDefined();
    expect(stored(services.credentials)).toEqual({ ...CREDENTIALS, instance: 'Zuhause' });
    expect(stored(others[0])).toMatchObject({ address: OFFICE, token: 'office', instance: 'Büro' });
    await show('Zuhause');
    expect([[...home.tokens], [...office.tokens]]).toEqual([['tok'], ['office']]);
  });

  test('from a QR code only after a yes, and the way back changes nothing', async () => {
    const office = named(OFFICE, 'Büro', 'office');
    const { services } = await startApp({ pebbos: [office] });
    openUrl(OFFICE_QR);
    await answerDialog('Abbrechen');
    expect(screen.queryByLabelText('Code')).toBeNull();
    openUrl(OFFICE_QR);
    await answerDialog(de.pebbos.next);
    expect(screen.getByLabelText<HTMLInputElement>('Code').value).toBe('042817');
    // The demo is for a phone without a Pebbo.
    expect(screen.queryByRole('button', { name: de.demo.start })).toBeNull();
    fireEvent.click(button(de.pebbos.back('192.168.1.20')));
    expect(screen.getByText('Hoi Sara!')).toBeDefined();
    expect(office.calls).toEqual([]);
    expect(stored(services.credentials)).toEqual(CREDENTIALS);
  });

  test('an access that is not confirmed yet stays, and is looked at when it is opened', async () => {
    const office = named(OFFICE, 'Büro', 'office');
    const answer = office.fetch;
    let lost = true;
    office.fetch = async (url, init) => {
      const reply = await answer(url, init);
      if (lost && url.endsWith('/me')) throw new TypeError('Network request failed');
      return reply;
    };
    const others = [memoryStore(), memoryStore(), memoryStore()];
    await startApp({ pebbos: [office], others });
    openUrl(OFFICE_QR);
    await answerDialog(de.pebbos.next);
    fireEvent.click(button('Koppeln'));
    expect((await screen.findByRole('alert')).textContent).toBe(de.errors.pairingUnconfirmed);
    fireEvent.click(button(de.pebbos.back('192.168.1.20')));
    lost = false;
    expect(stored(others[0])).toMatchObject({ token: 'office' });
    await show('192.168.1.30');
    expect(title()).toBe('192.168.1.30');
    expect([...office.tokens]).toEqual(['office']);
  });

  test('asks before it pairs with an address that is paired already', async () => {
    const { home } = await startBoth();
    openTab('Einstellungen');
    fireEvent.click(button(de.pebbos.add));
    type('Adresse von Pebbo', '192.168.1.20');
    type('Code', '042817');
    const before = home.calls.length;
    fireEvent.click(button('Koppeln'));
    expect(dialog.text).toBe(de.pebbos.same('Zuhause'));
    await answerDialog('Abbrechen');
    expect(home.calls).toHaveLength(before);
    home.token = 'second';
    fireEvent.click(button('Koppeln'));
    await answerDialog('Koppeln');
    await screen.findByText('Hoi Sara!');
    // Even two with the same name and address can be told apart.
    expect(button('Zuhause (192.168.1.20)')).toBeDefined();
    expect(button('Zuhause (192.168.1.20) 2')).toBeDefined();
  });

  test('two with the same name show their addresses', async () => {
    const others = [memoryStore(OFFICE_ACCESS.replace('Büro', 'Zuhause')), memoryStore(), memoryStore()];
    await startBoth({ others });
    expect(title()).toBe('Zuhause (192.168.1.20)');
    expect(button('Zuhause (192.168.1.30)')).toBeDefined();
  });

  test('says when every place is taken, also for a QR code', async () => {
    const access = (number: number) =>
      memoryStore(JSON.stringify({ ...CREDENTIALS, address: `http://192.168.1.3${number}:8100`, token: `t${number}` }));
    await startApp({ others: [access(1), access(2), access(3)] });
    openTab('Einstellungen');
    expect(screen.getByText(de.pebbos.full)).toBeDefined();
    expect(screen.queryByRole('button', { name: de.pebbos.add })).toBeNull();
    openUrl('pebbo://pair?address=http://192.168.1.40:8100&code=042817');
    expect(dialog.text).toBe(de.pebbos.full);
  });
});

describe('changing between them', () => {
  test('leaves nothing of the one before on any tab', async () => {
    const { home, office, services } = await startBoth({}, (one, other) => {
      one.reminders = [reminder(1, 'Kuchen backen')];
      one.memories = [memory(1, 'Mag Tee')];
      one.notifications = [due(1, 'Wäsche')];
      one.approvals = [approval(7)];
      other.reminders = [reminder(1, 'Drucker bestellen')];
    });
    // Each list is on the screen once, also those of the tabs in the background.
    for (const [name, text] of [['Erinnerungen', 'Kuchen backen'], ['Gedächtnis', 'Mag Tee']] as const) {
      openTab(name);
      await screen.findByText(text);
    }
    openTab('Chat');
    type('Nachricht an Pebbo', 'Hallo Zuhause');
    fireEvent.click(button('Senden'));
    await screen.findByLabelText('Pebbo: Echo: Hallo Zuhause');

    await show('Büro');
    expect(announced.at(-1)).toBe(de.pebbos.now('Büro'));
    expect(title()).toBe('Büro');
    openTab('Erinnerungen');
    expect(await screen.findByText('Drucker bestellen')).toBeDefined();
    openTab('Gedächtnis');
    expect(await screen.findByText(de.memories.emptyTitle)).toBeDefined();
    expect(document.body.textContent).not.toMatch(/Kuchen|Mag Tee|Wäsche|Jonas|Hallo Zuhause/);
    expect(screen.getByRole('tab', { name: /Freigaben/ }).textContent).toBe('Freigaben');

    // Only the one that is shown is asked.
    const before = home.calls.length;
    await comeBack();
    expect(home.calls).toHaveLength(before);
    expect(office.calls).toContain('GET /notifications');
    expect(services.selection.value).toBe('1');
  });

  test('the next start opens the one that was shown last', async () => {
    const { home } = await startBoth({ selection: memoryStore('1') });
    expect(title()).toBe('Büro');
    expect(home.calls).toEqual([]);
  });

  test('works from every tab, in both languages', async () => {
    await startBoth({ language: 'en' });
    for (const name of Object.values(en.tabs)) {
      openTab(name);
      expect(await screen.findByRole('button', { name: 'Büro' })).toBeDefined();
    }
    await show('Büro');
    expect(announced.at(-1)).toBe(en.pebbos.now('Büro'));
    openTab(en.tabs.settings);
    expect(screen.getByText(en.pebbos.hint)).toBeDefined();
  });

  test('late answers of the one before are neither shown nor said', async () => {
    const answer = later<object>();
    const { home } = await startBoth({}, (one) => (one.chat = () => answer.promise));
    type('Nachricht an Pebbo', 'Frage an Zuhause');
    fireEvent.click(button('Senden'));
    const gate = later();
    home.gate = gate.promise;
    home.notifications = [due(3, 'Wäsche')];
    home.approvals = [approval(7)];
    await comeBack();
    await show('Büro');
    announced.length = 0;
    await answer.arrive({ answer: 'Kuchen backen', emotion: 'happy', actions: [] });
    await gate.arrive();
    await settle();
    expect(document.body.textContent).not.toMatch(/Kuchen|Wäsche|Jonas|Frage an/);
    expect(announced).toEqual([]);
  });

  test('the state of my voice is that of the Pebbo that is shown, and so is what I agree to', async () => {
    const since = { samples: 6, agreed_at: 1_766_000_000, agreed_via: 'conversation' } as const;
    const { home, office } = await startBoth({}, (one) => one.voice.set({ status: 'on', ...since }));
    openTab('Einstellungen');
    expect(await screen.findByText(de.voice.states.on)).toBeDefined();
    fireEvent.click(button(de.voice.withdraw));

    // Until the other one has answered, nothing is said about the voice.
    const gate = later();
    office.gate = gate.promise;
    await show('Büro');
    openTab('Einstellungen');
    expect(screen.queryByText(de.voice.states.on)).toBeNull();
    expect(screen.queryByRole('button', { name: de.voice.pause })).toBeNull();
    await gate.arrive();
    expect(await screen.findByText(de.voice.states.off)).toBeDefined();
    // The question whether to take it back was about the one before.
    await answerDialog(de.voice.confirm);
    await settle();
    expect([home.voice.decided, office.voice.decided]).toEqual([[], []]);

    fireEvent.click(button(de.voice.agree));
    expect(await screen.findByText(de.voice.states.on)).toBeDefined();
    expect([home.voice.decided, office.voice.decided]).toEqual([[], ['agree']]);
    expect(home.voice.view).toMatchObject(since);
  });

  test('a late answer about my voice stays with the Pebbo that gave it', async () => {
    const { home, office } = await startBoth();
    openTab('Einstellungen');
    await screen.findByText(de.voice.states.off);
    const gate = later();
    home.gate = gate.promise;
    fireEvent.click(button(de.voice.agree));
    await show('Büro');
    openTab('Einstellungen');
    expect(await screen.findByText(de.voice.states.off)).toBeDefined();
    announced.length = 0;
    await gate.arrive();
    await settle();
    expect(home.voice.decided).toEqual(['agree']);
    expect(office.voice.decided).toEqual([]);
    expect(screen.getByText(de.voice.states.off)).toBeDefined();
    expect(screen.queryByText(de.voice.states.on)).toBeNull();
    expect(announced).toEqual([]);
  });

  test('a late refusal of the one before ends nothing until that one is shown', async () => {
    const { home, services } = await startBoth();
    const gate = later();
    home.gate = gate.promise;
    await comeBack();
    await show('Büro');
    home.status = 401;
    await gate.arrive();
    await settle();
    expect(title()).toBe('Büro');
    expect(stored(services.credentials)).toMatchObject({ token: 'tok' });

    await show('Zuhause');
    expect(screen.getByRole('alert').textContent).toBe(de.refused.text);
    // It is not asked again by changing back and forth.
    const before = home.calls.length;
    await show('Büro');
    expect(title()).toBe('Büro');
    await show('Zuhause');
    expect(home.calls).toHaveLength(before);
    fireEvent.click(button(de.refused.remove));
    expect(dialog.title).toBe(de.refused.removeTitle('Zuhause'));
    await answerDialog(de.refused.remove);
    await waitFor(() => expect(services.credentials.value).toBeNull());
    expect(dialog.text).toBe(`${de.pebbos.ended.unpairedHereOnly('Zuhause')} ${de.pebbos.now('Büro')}`);
    expect(title()).toBe('Pebbo');
  });
});

describe('what someone decides counts for the Pebbo that showed it', () => {
  test('a reminder with the same number at both is closed at one', async () => {
    const { home, office } = await startBoth({}, (one, other) => {
      one.notifications = [due(5, 'Wäsche')];
      other.notifications = [due(5, 'Sitzung')];
    });
    openTab('Erinnerungen');
    const seen = (await screen.findAllByRole('button', { name: de.due.seen }))[0]!;
    await show('Büro');
    // The button of before is gone, and a tap on what is left of it reaches nobody.
    fireEvent.click(seen);
    await settle();
    expect([home.acknowledged, office.acknowledged]).toEqual([[], []]);
    fireEvent.click((await screen.findAllByRole('button', { name: de.due.seen }))[0]!);
    await settle();
    expect([home.acknowledged, office.acknowledged]).toEqual([[], [[5]]]);
  });

  test('a yes to a question of the one before reaches neither', async () => {
    const { home, office } = await startBoth({}, (one, other) => {
      one.approvals = [approval(7)];
      other.approvals = [approval(7)];
    });
    openTab('Freigaben');
    await tapOnceFree(APPROVE);
    await show('Büro');
    await answerDialog('Freigeben');
    await settle();
    expect([home.decided, office.decided]).toEqual([[], []]);
  });

  test('a decision on its way stays with the one it was made for', async () => {
    const { home, office } = await startBoth({}, (one, other) => {
      one.approvals = [approval(7)];
      other.approvals = [approval(7)];
    });
    const answer = later<Response>();
    home.decision = () => answer.promise;
    openTab('Freigaben');
    await tapOnceFree(APPROVE);
    await answerDialog('Freigeben');
    await show('Büro');
    announced.length = 0;
    await answer.arrive(home.carryOut(7, true));
    await settle();
    expect([home.decided, office.decided]).toEqual([[[7, true]], []]);
    expect(announced).toEqual([]);
    openTab('Freigaben');
    expect(button(APPROVE)).toBeDefined();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  test.each([
    ['reminder', 'Erinnerungen', 'Absagen'],
    ['memory', 'Gedächtnis', 'Löschen'],
  ])('a question about removing a %s ends with the change', async (_, tab, remove) => {
    const { home, office } = await startBoth({}, (one, other) => {
      for (const pebbo of [one, other]) {
        pebbo.reminders = [reminder(1, 'Paket')];
        pebbo.memories = [memory(1, 'Paket')];
      }
    });
    openTab(tab);
    fireEvent.click(await screen.findByRole('button', { name: `${remove}: Paket` }));
    await show('Büro');
    await answerDialog(remove);
    await settle();
    expect([...home.calls, ...office.calls].filter((call) => call.startsWith('DELETE'))).toEqual([]);
  });
});

describe('unpairing one', () => {
  test('during a request leaves the other as it is', async () => {
    const answer = later<object>();
    const { office, services } = await startBoth({}, (one) => (one.chat = () => answer.promise));
    type('Nachricht an Pebbo', 'Hallo');
    fireEvent.click(button('Senden'));
    openTab('Einstellungen');
    fireEvent.click(button('Entkoppeln'));
    expect(dialog.title).toBe(de.pebbos.unpairTitle('Zuhause'));
    await answerDialog('Entkoppeln');
    await waitFor(() => expect(services.credentials.value).toBeNull());
    expect(dialog.text).toBe(`${de.pebbos.ended.unpaired('Zuhause')} ${de.pebbos.now('Büro')}`);
    await answer.arrive({ answer: 'Zu spät', emotion: 'happy', actions: [] });
    await settle();
    expect(screen.queryByText(/Zu spät/)).toBeNull();
    expect(screen.getByText('Hoi Sara!')).toBeDefined();
    expect(office.calls).not.toContain('DELETE /me');
    expect(services.selection.value).toBe('1');
    // One alone cannot be mixed up, so the bar is gone.
    expect(screen.queryByRole('button', { name: 'Büro' })).toBeNull();
  });

  test('that is finished after changing to the other does not leave that', async () => {
    const { home, services } = await startBoth();
    const gate = later();
    home.gate = gate.promise;
    await unpairNow();
    await show('Büro');
    await gate.arrive();
    await waitFor(() => expect(services.credentials.value).toBeNull());
    expect(dialog.text).toBe(de.pebbos.ended.unpaired('Zuhause'));
    expect(screen.getByText('Hoi Sara!')).toBeDefined();
  });

  test('that cannot be reached says what is left to do, and the last one leads to pairing', async () => {
    const { home, services } = await startBoth();
    home.offline = true;
    await unpairNow();
    await waitFor(() => expect(services.credentials.value).toBeNull());
    expect(dialog.text).toBe(`${de.pebbos.ended.unpairedHereOnly('Zuhause')} ${de.pebbos.now('Büro')}`);
    await unpairNow();
    expect(dialog.title).toBe(de.settings.unpairTitle);
    expect(await screen.findByText('Hoi! Ich bin Pebbo.')).toBeDefined();
  });
});

describe('trouble with one', () => {
  test('that does not answer keeps nobody from the other', async () => {
    const { home, office } = await startBoth({}, (one, other) => {
      one.gate = new Promise(() => undefined);
      other.reminders = [reminder(1, 'Drucker bestellen')];
    });
    await show('Büro');
    openTab('Erinnerungen');
    expect(await screen.findByText('Drucker bestellen')).toBeDefined();
    home.gate = undefined;
    home.offline = true;
    await show('Zuhause');
    expect(announced.at(-1)).toBe(de.errors.offline);
    // It recovers by itself.
    home.offline = false;
    await comeBack();
    expect(screen.queryByText(de.chat.unreachable)).toBeNull();
    expect(office.offline).toBe(false);
  });

  test('whose access cannot be read leaves the other, and is not written over', async () => {
    const broken = { ...memoryStore(OFFICE_ACCESS), load: () => Promise.reject(new Error('locked')) };
    const others = [broken, memoryStore(), memoryStore()];
    const third = named('http://192.168.1.40:8100', 'Werkstatt', 'third');
    await startBoth({ others, pebbos: [third] });
    // Which one this is stays clear, although only one can be read.
    expect(title()).toBe('Zuhause');
    expect(button('Zuhause')).toBeDefined();
    openTab('Einstellungen');
    expect(screen.getByText(de.pebbos.unreadable)).toBeDefined();
    openUrl('pebbo://pair?address=http://192.168.1.40:8100&code=042817');
    await answerDialog(de.pebbos.next);
    fireEvent.click(button('Koppeln'));
    await screen.findByText('Hoi Sara!');
    expect(broken.value).toBe(OFFICE_ACCESS);
    expect(stored(others[1])).toMatchObject({ token: 'third' });
  });
});

describe('a Pebbo that refuses the phone', () => {
  /** Two Wi-Fis whose Pebbos have the same address. Each knows only the access it gave out. */
  function twoNetworks() {
    const home = named(ADDRESS, 'Zuhause', 'tok');
    const office = named(ADDRESS, 'Büro', 'office');
    const wifi = { now: office };
    const pebbo = new FakePebbo();
    pebbo.fetch = async (url, init) => {
      const token = new Headers(init?.headers).get('Authorization');
      const reply = await wifi.now.fetch(url, init);
      return token && token !== `Bearer ${wifi.now.token}` ? Response.json({}, { status: 401 }) : reply;
    };
    home.reminders = [reminder(1, 'Kuchen backen')];
    return { home, office, wifi, pebbo };
  }
  const access = () => memoryStore(HOME_ACCESS);
  const SAME_QR = `pebbo://pair?address=${ADDRESS}&code=042817`;
  const refusal = async () => expect((await screen.findByRole('alert')).textContent).toBe(de.refused.text);

  test('is not asked again, and one tap is enough back in the right Wi-Fi', async () => {
    const { home, office, wifi, pebbo } = twoNetworks();
    const credentials = access();
    await startApp({ pebbo, credentials });
    await refusal();
    await settle();
    expect(screen.queryByText('Hoi Sara!')).toBeNull();
    expect(screen.queryAllByRole('tab')).toEqual([]);
    const before = office.calls.length;
    for (let time = 0; time < 3; time += 1) await comeBack();
    expect(office.calls).toHaveLength(before);

    // Still in the wrong Wi-Fi: one question for each tap.
    await tapOnceFree(de.refused.retry);
    await settle();
    await refusal();
    expect(office.calls.slice(before)).toEqual(['GET /me']);
    expect(credentials.value).toBe(HOME_ACCESS);

    wifi.now = home;
    await tapOnceFree(de.refused.retry);
    expect(await screen.findByText('Hoi Sara!')).toBeDefined();
    openTab('Erinnerungen');
    expect(await screen.findByText('Kuchen backen')).toBeDefined();
    expect(announced).toEqual([de.refused.text, de.refused.text, de.settings.connected]);
  });

  test('says why a retry failed', async () => {
    const { pebbo, wifi } = twoNetworks();
    const credentials = access();
    await startApp({ pebbo, credentials });
    await refusal();
    wifi.now.offline = true;
    await tapOnceFree(de.refused.retry);
    expect(await screen.findByText(de.errors.offline)).toBeDefined();
    expect(credentials.value).toBe(HOME_ACCESS);
  });

  test('after a restart asks once more, and goes on by itself in the right Wi-Fi', async () => {
    const { home, wifi, pebbo } = twoNetworks();
    const credentials = access();
    const first = await startApp({ pebbo, credentials });
    await refusal();
    first.view.unmount();
    const second = await startApp({ pebbo, credentials });
    await refusal();
    second.view.unmount();
    wifi.now = home;
    await startApp({ pebbo, credentials });
    await settle();
    expect(screen.getByText('Hoi Sara!')).toBeDefined();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(credentials.value).toBe(HOME_ACCESS);
  });

  test('leaves the way free to pair the one that is here, and both work in their own Wi-Fi', async () => {
    const { home, wifi, pebbo, office } = twoNetworks();
    office.reminders = [reminder(1, 'Drucker bestellen')];
    const credentials = access();
    const others = [memoryStore(), memoryStore(), memoryStore()];
    await startApp({ pebbo, credentials, others });
    // The code is scanned before the refusal has arrived or after it: the question stays either way.
    openUrl(SAME_QR);
    await refusal();
    await answerDialog(de.pebbos.next);
    fireEvent.click(button('Koppeln'));
    expect(dialog.text).toBe(de.pebbos.same('Zuhause'));
    await answerDialog('Koppeln');
    await screen.findByText('Hoi Sara!');
    expect(title()).toBe('Büro');
    openTab('Erinnerungen');
    expect(await screen.findByText('Drucker bestellen')).toBeDefined();
    expect(credentials.value).toBe(HOME_ACCESS);
    expect(stored(others[0])).toMatchObject({ address: ADDRESS, token: 'office' });

    wifi.now = home;
    await comeBack();
    await refusal();
    expect(document.body.textContent).not.toMatch(/Drucker/);
    await show('Zuhause');
    await tapOnceFree(de.refused.retry);
    await screen.findByText('Hoi Sara!');
    openTab('Erinnerungen');
    expect(await screen.findByText('Kuchen backen')).toBeDefined();
    expect(stored(others[0])).toMatchObject({ token: 'office' });
  });

  test('is really over: the pairing goes only after a yes, and then a new one begins', async () => {
    const pebbo = named(ADDRESS, 'Zuhause', 'tok');
    pebbo.status = 401;
    const credentials = access();
    await startApp({ pebbo, credentials });
    await refusal();
    await tapOnceFree(de.refused.remove);
    await answerDialog('Abbrechen');
    expect(credentials.value).toBe(HOME_ACCESS);
    await answerDialog(de.refused.remove);
    expect(await screen.findByText('Hoi! Ich bin Pebbo.')).toBeDefined();
    expect(credentials.value).toBeNull();
    // Nobody knows whether it was that Pebbo, so there may be something left to do.
    expect(screen.getByRole('alert').textContent).toBe(de.notices.unpairedHereOnly);
    pebbo.status = undefined;
    openUrl(SAME_QR);
    fireEvent.click(button('Koppeln'));
    expect(await screen.findByText('Hoi Sara!')).toBeDefined();
  });

  test('stays, with the reason, when the phone cannot delete the access', async () => {
    const { pebbo } = twoNetworks();
    const credentials = { ...access(), clear: () => Promise.reject(new Error('locked')) };
    await startApp({ pebbo, credentials, language: 'en' });
    expect(await screen.findByText(en.refused.text)).toBeDefined();
    await tapOnceFree(en.refused.remove);
    await answerDialog(en.refused.remove);
    expect(await screen.findByText(en.errors.failed)).toBeDefined();
    expect(button(en.refused.retry).getAttribute('aria-disabled')).not.toBe('true');
  });
});

describe('a core from before the outbox', () => {
  test.each([
    ['de', de],
    ['en', en],
  ] as const)('closes nothing, and the app says that it has to be updated (%s)', async (language, strings) => {
    const pebbo = new FakePebbo();
    pebbo.beforeOutbox = true;
    pebbo.notifications = [due(5, 'Wäsche')];
    await startApp({ pebbo, language });
    openTab(strings.tabs.reminders);
    fireEvent.click((await screen.findAllByRole('button', { name: strings.due.seen }))[0]!);
    expect((await screen.findByRole('alert')).textContent).toBe(strings.errors.outdated);
    expect(announced.at(-1)).toBe(strings.errors.outdated);
    expect(screen.getAllByLabelText(/^Wäsche/).length).toBeGreaterThan(0);
    expect(pebbo.notifications).toHaveLength(1);
    expect(pebbo.calls.filter((call) => call.startsWith('POST'))).toEqual(['POST /notifications/ack']);
  });
});
