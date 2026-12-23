// @vitest-environment jsdom
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import {
  announced,
  answerDialog,
  CREDENTIALS,
  dialog,
  FakePebbo,
  memoryStore,
  openUrl,
  setPhoneLanguage,
  startApp,
} from './test/phone';

const button = (name: string) => screen.getByRole('button', { name });
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const openTab = (name: string) => fireEvent.click(screen.getByRole('tab', { name: new RegExp(`^${name}`) }));

/** A reminder due tomorrow at eight in the phone's time zone. */
function tomorrowAtEight(id = 1, text = 'Paket abholen') {
  const due = new Date();
  due.setDate(due.getDate() + 1);
  due.setHours(8, 0, 0, 0);
  return { id, person_id: 2, text, due_at: due.getTime() / 1000, due_text: 'morgen um 8 Uhr' };
}

describe('pairing', () => {
  test('pairs with a typed address and code and opens the chat', async () => {
    const { services } = await startApp({ paired: false });
    expect(button('Koppeln').getAttribute('aria-disabled')).toBe('true');

    type('Adresse von Pebbo', '192.168.1.20');
    type('Code', '042 817');
    fireEvent.click(button('Koppeln'));

    await screen.findByText('Hoi Sara!');
    expect(announced).toContain('Gekoppelt. Hoi Sara!');
    // Without a name of its own, the phone gets the one shown in the field.
    expect(JSON.parse(services.credentials.value ?? '')).toMatchObject({ token: 'tok', phoneName: 'Mein Handy' });
  });

  test('fills in the scanned QR code', async () => {
    await startApp({ paired: false });
    openUrl('pebbo://pair?address=http://192.168.1.20:8100&code=042817');
    expect(screen.getByLabelText<HTMLInputElement>('Code').value).toBe('042817');
    expect(screen.getByText(/Der QR-Code ist gelesen/)).toBeDefined();
    fireEvent.click(button('Koppeln'));
    await screen.findByText('Hoi Sara!');
  });

  test.each([
    ['a wrong code', '192.168.1.20', '111111', /Dieser Code stimmt nicht/],
    ['an address outside the home network', 'pebbo.example.org', '042817', /liegt nicht in deinem Heimnetz/],
    ['an unusable address', 'ftp://192.168.1.20', '042817', /muss mit http/],
  ])('explains %s and stays on the form', async (_, address, code, message) => {
    const { services } = await startApp({ paired: false });
    type('Adresse von Pebbo', address);
    type('Code', code);
    fireEvent.click(button('Koppeln'));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(message);
    expect(announced.at(-1)).toMatch(message);
    expect(services.credentials.value).toBeNull();
    expect(button('Koppeln').getAttribute('aria-disabled')).not.toBe('true');
  });

  test('sends nothing to an address outside the home network', async () => {
    const { pebbo } = await startApp({ paired: false });
    openUrl('pebbo://pair?address=https://pebbo.example.org&code=042817');
    expect(screen.getByRole('alert').textContent).toMatch(/gehört nicht zu einem Pebbo in deinem Heimnetz/);
    expect(screen.getByLabelText<HTMLInputElement>('Code').value).toBe('');
    type('Adresse von Pebbo', 'https://pebbo.example.org');
    type('Code', '042817');
    fireEvent.click(button('Koppeln'));
    await waitFor(() => expect(screen.getAllByRole('alert')).toHaveLength(2));
    expect(pebbo.calls).toEqual([]);
  });

  test('explains when Pebbo cannot be reached or the access cannot be stored', async () => {
    const pebbo = new FakePebbo();
    pebbo.offline = true;
    const credentials = { ...memoryStore(), save: () => Promise.reject(new Error('locked')) };
    await startApp({ paired: false, pebbo, credentials });
    type('Adresse von Pebbo', '192.168.1.20');
    type('Code', '042817');
    fireEvent.click(button('Koppeln'));
    expect((await screen.findByRole('alert')).textContent).toMatch(/nicht erreichbar/);
    pebbo.offline = false;
    fireEvent.click(button('Koppeln'));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/nicht sicher speichern/));
  });

  test('does not hang when the stored access cannot be read', async () => {
    await startApp({ credentials: { ...memoryStore(), load: () => Promise.reject(new Error('broken')) } });
    expect(screen.getByRole('alert').textContent).toMatch(/liess sich nicht lesen/);
  });

  test('a paired phone has to be unpaired before it pairs again', async () => {
    await startApp();
    openUrl('pebbo://pair?address=http://192.168.1.30:8100&code=042817');
    expect(dialog.title).toBe('Schon gekoppelt');
    expect(screen.getByText('Hoi Sara!')).toBeDefined();
  });
});

describe('languages', () => {
  test('follows the phone while the app is open', async () => {
    await startApp();
    expect(screen.getByRole('tab', { name: /^Erinnerungen/ })).toBeDefined();
    setPhoneLanguage('en-GB', 'de-CH');
    expect(screen.getByRole('tab', { name: /^Reminders/ })).toBeDefined();
    expect(screen.getByText('Hi Sara!')).toBeDefined();
    expect(screen.queryByText('Hoi Sara!')).toBeNull();
  });

  test('a language chosen in the settings applies at once and is kept', async () => {
    const { services } = await startApp();
    openTab('Einstellungen');
    fireEvent.click(await screen.findByText('English'));
    expect(screen.getByRole('tab', { name: /^Settings/ })).toBeDefined();
    await waitFor(() => expect(services.language.value).toBe('en'));
    setPhoneLanguage('de-DE');
    expect(screen.getByRole('tab', { name: /^Settings/ })).toBeDefined();

    fireEvent.click(screen.getByText('Automatic'));
    expect(screen.getByRole('tab', { name: /^Einstellungen/ })).toBeDefined();
  });

  test('starts in the kept language, and an error on screen changes with it', async () => {
    const pebbo = new FakePebbo();
    pebbo.offline = true;
    await startApp({ language: 'en', pebbo });
    openTab('Memory');
    const memory = await screen.findAllByText('Pebbo cannot be reached right now. Are you on the same Wi-Fi as Pebbo?');
    expect(memory.length).toBeGreaterThan(0);
    openTab('Settings');
    fireEvent.click(await screen.findByText('Deutsch'));
    expect(screen.queryByText(/cannot be reached/)).toBeNull();
    expect(screen.getAllByText(/ist gerade nicht erreichbar/).length).toBeGreaterThan(0);
  });
});

describe('chat', () => {
  test('sends a message and shows and says what Pebbo answers and did', async () => {
    const pebbo = new FakePebbo();
    pebbo.chat = () => ({ answer: 'Gern!', emotion: 'happy', actions: ['Hab ich mir gemerkt: Mag Tee.'] });
    await startApp({ pebbo });
    expect(button('Senden').getAttribute('aria-disabled')).toBe('true');

    type('Nachricht an Pebbo', 'Merk dir, ich mag Tee');
    fireEvent.click(button('Senden'));

    expect(await screen.findByLabelText('Du: Merk dir, ich mag Tee')).toBeDefined();
    expect(await screen.findByLabelText('Pebbo: Gern! Erledigt: Hab ich mir gemerkt: Mag Tee.')).toBeDefined();
    expect(announced).toContain('Pebbo: Gern!\nErledigt: Hab ich mir gemerkt: Mag Tee.');
    expect(screen.getByRole('img', { name: 'Pebbo freut sich' })).toBeDefined();
  });

  test('shows that Pebbo thinks and sends nothing twice', async () => {
    const pebbo = new FakePebbo();
    let answer: (reply: object) => void = () => undefined;
    pebbo.chat = () => new Promise((resolve) => (answer = resolve));
    await startApp({ pebbo });
    type('Nachricht an Pebbo', 'Hallo');
    fireEvent.click(button('Senden'));
    expect(await screen.findByText('Denkt nach …')).toBeDefined();
    type('Nachricht an Pebbo', 'Noch etwas');
    expect(button('Senden').getAttribute('aria-disabled')).toBe('true');
    await waitFor(() => expect(pebbo.calls).toContain('POST /chat'));
    await act(async () => answer({ answer: 'Hoi!', emotion: 'neutral', actions: [] }));
    expect(await screen.findByText('Hoi!')).toBeDefined();
    expect(pebbo.calls.filter((call) => call === 'POST /chat')).toHaveLength(1);
  });

  test('a message that failed says why and can be sent again', async () => {
    const pebbo = new FakePebbo();
    await startApp({ pebbo });
    pebbo.status = 503;
    type('Nachricht an Pebbo', 'Hallo');
    fireEvent.click(button('Senden'));
    // The core's own German message is never shown, the app has a text in both languages.
    expect(await screen.findByText(/kann gerade nicht nachdenken/)).toBeDefined();
    pebbo.status = undefined;
    fireEvent.click(button('Nochmals senden'));
    expect(await screen.findByText('Echo: Hallo')).toBeDefined();
    expect(screen.getAllByText('Hallo')).toHaveLength(1);
    expect(screen.queryByText(/kann gerade nicht nachdenken/)).toBeNull();
  });

  test('a suggestion fills the message without sending it', async () => {
    const { pebbo } = await startApp();
    fireEvent.click(button('Was steht heute an?'));
    expect(screen.getByLabelText<HTMLTextAreaElement>('Nachricht an Pebbo').value).toBe('Was steht heute an?');
    expect(pebbo.calls).not.toContain('POST /chat');
  });

  test('says when Pebbo is out of reach', async () => {
    const pebbo = new FakePebbo();
    pebbo.offline = true;
    await startApp({ pebbo });
    expect(await screen.findByText('Nicht erreichbar')).toBeDefined();
  });
});

describe('reminders', () => {
  test('due ones are announced, badged and acknowledged', async () => {
    const pebbo = new FakePebbo();
    pebbo.notifications = [{ id: 4, kind: 'reminder', text: 'Tee trinken', due_at: Date.now() / 1000, due_text: 'jetzt' }];
    await startApp({ pebbo });
    expect((await screen.findAllByText('Tee trinken')).length).toBeGreaterThan(0);
    expect(announced).toContain('Erinnerung: Tee trinken');
    expect(within(screen.getByRole('tab', { name: /Erinnerungen/ })).getByText('1')).toBeDefined();
    fireEvent.click(screen.getAllByRole('button', { name: 'Gesehen' })[0]!);
    await waitFor(() => expect(screen.queryByText('Tee trinken')).toBeNull());
    expect(pebbo.calls).toContain('POST /notifications/ack');
  });

  test('shows open ones in the phone’s language and cancels one after asking', async () => {
    const pebbo = new FakePebbo();
    pebbo.reminders = [tomorrowAtEight(1, 'Paket abholen'), tomorrowAtEight(2, 'Blumen giessen')];
    await startApp({ pebbo });
    setPhoneLanguage('en-GB');
    openTab('Reminders');
    expect(await screen.findAllByText('Tomorrow, 08:00')).toHaveLength(2);

    fireEvent.click(button('Cancel reminder: Paket abholen'));
    expect(dialog).toMatchObject({ title: 'Cancel this reminder?', text: 'Paket abholen' });
    expect(pebbo.calls).not.toContain('DELETE /reminders/1');
    await answerDialog('Cancel reminder');
    await waitFor(() => expect(screen.queryByText('Paket abholen')).toBeNull());
    expect(announced).toContain('Reminder cancelled');
    expect(screen.getByText('Blumen giessen')).toBeDefined();
  });

  test('an empty list leads to the chat', async () => {
    await startApp();
    openTab('Erinnerungen');
    expect(await screen.findByText('Nichts offen')).toBeDefined();
    fireEvent.click(screen.getAllByRole('button', { name: 'Pebbo schreiben' })[0]!);
    await waitFor(() => expect(screen.getByRole('tab', { name: /^Chat/ }).getAttribute('aria-selected')).toBe('true'));
  });
});

describe('memories', () => {
  const memory = { id: 5, person_id: 2, kind: 'fact' as const, text: 'Mag Tee', source: 'learned', created_at: 0 };

  test('shows where an entry comes from and forgets it after asking', async () => {
    const pebbo = new FakePebbo();
    pebbo.memories = [memory];
    await startApp({ pebbo });
    openTab('Gedächtnis');
    expect(await screen.findByText('Nebenbei gelernt')).toBeDefined();
    fireEvent.click(button('Löschen: Mag Tee'));
    await answerDialog('Abbrechen');
    expect(screen.getByText('Mag Tee')).toBeDefined();
    fireEvent.click(button('Löschen: Mag Tee'));
    await answerDialog('Löschen');
    expect(await screen.findByText('Noch nichts gemerkt')).toBeDefined();
  });

  test('can be loaded again after an error, and keeps the last state while offline', async () => {
    const pebbo = new FakePebbo();
    pebbo.memories = [memory];
    pebbo.status = 500;
    await startApp({ pebbo });
    openTab('Gedächtnis');
    expect((await screen.findAllByText('Das hat nicht geklappt.')).length).toBeGreaterThan(0);
    pebbo.status = undefined;
    for (const retry of screen.getAllByRole('button', { name: 'Nochmals versuchen' })) fireEvent.click(retry);
    expect(await screen.findByText('Mag Tee')).toBeDefined();

    pebbo.offline = true;
    fireEvent.click(button('Löschen: Mag Tee'));
    await answerDialog('Löschen');
    expect(await screen.findByText(/Du siehst den letzten Stand/)).toBeDefined();
    expect(screen.getByText('Mag Tee')).toBeDefined();
  });
});

describe('settings and signing out', () => {
  test('shows the connection and checks it again', async () => {
    const { pebbo } = await startApp();
    openTab('Einstellungen');
    expect(await screen.findByLabelText('Status: Verbunden')).toBeDefined();
    expect(screen.getByLabelText('Version: 9.8.7')).toBeDefined();
    expect(screen.getByLabelText('Person: Sara (Erwachsen)')).toBeDefined();
    pebbo.offline = true;
    fireEvent.click(button('Verbindung prüfen'));
    expect(await screen.findByLabelText('Status: Nicht verbunden')).toBeDefined();
    expect(announced.at(-1)).toMatch(/nicht erreichbar/);
  });

  test('unpairs after asking and forgets the token', async () => {
    const { pebbo, services } = await startApp();
    openTab('Einstellungen');
    fireEvent.click(button('Entkoppeln'));
    expect(services.credentials.value).not.toBeNull();
    await answerDialog('Entkoppeln');
    expect(await screen.findByText('Hoi! Ich bin Pebbo.')).toBeDefined();
    expect(pebbo.calls).toContain('DELETE /me');
    expect(services.credentials.value).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  test('unpairs without Pebbo too, and says what is left to do', async () => {
    const { pebbo, services } = await startApp();
    pebbo.offline = true;
    openTab('Einstellungen');
    fireEvent.click(button('Entkoppeln'));
    await answerDialog('Entkoppeln');
    expect((await screen.findByRole('alert')).textContent).toMatch(/Entferne es auch im Kontrollzentrum/);
    expect(services.credentials.value).toBeNull();
  });

  test('returns to pairing when the phone was removed in the control centre', async () => {
    const pebbo = new FakePebbo();
    pebbo.status = 401;
    const { services } = await startApp({ pebbo });
    expect((await screen.findByRole('alert')).textContent).toMatch(/im Kontrollzentrum entkoppelt/);
    await waitFor(() => expect(services.credentials.value).toBeNull());
  });

  test('ignores a stored address outside the home network', async () => {
    const credentials = memoryStore(JSON.stringify({ ...CREDENTIALS, address: 'http://pebbo.example.org' }));
    const { pebbo } = await startApp({ credentials });
    expect(screen.getByText('Hoi! Ich bin Pebbo.')).toBeDefined();
    expect(credentials.value).toBeNull();
    expect(pebbo.calls).toEqual([]);
  });
});
