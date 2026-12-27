// @vitest-environment jsdom
/** The person's lists on the phone: see, tick off, change and remove, each only for the entry as it was shown. */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import type { AppListEntry } from '@pebbo/contracts';
import { announced, answerDialog, button, dialog, FakePebbo, listEntry, openTab, settle, startApp, tapOnceFree, type } from './test/phone';
import { de } from './i18n/de';
import { en } from './i18n/en';

const texts = de.lists;

async function openLists(entries: AppListEntry[] | undefined, language: 'de' | 'en' = 'de') {
  const pebbo = new FakePebbo();
  pebbo.entries = entries;
  await startApp({ pebbo, language });
  const strings = { de, en }[language];
  openTab(strings.tabs.memories);
  fireEvent.click(button(strings.lists.title));
  await settle();
  return pebbo;
}

const sent = (pebbo: FakePebbo) => pebbo.calls.filter((call) => !call.startsWith('GET'));

describe('the lists', () => {
  test.each([
    ['de', 'Liste «Einkauf»', 'Aufgabe · Fällig: Fr., 15. Januar 2027', 'Erledigt · Liste «Einkauf»'],
    ['en', 'List “Einkauf”', 'Task · Due: Fri, January 15, 2027', 'Done · List “Einkauf”'],
  ] as const)('show each entry with its list, its day and whether it is done (%s)', async (language, list, task, done) => {
    await openLists(
      [
        listEntry(1, { text: 'Brot', done: true }),
        listEntry(2, { text: 'Steuern', kind: 'task', list: '', due: '2027-01-15' }),
        listEntry(3),
      ],
      language,
    );
    expect(['Milch', 'Steuern', 'Brot'].map((text) => screen.getByText(text).nextSibling?.textContent)).toEqual([list, task, done]);
    // What is done stands at the end.
    const order = screen.getAllByText(/^(Milch|Steuern|Brot)$/).map(({ textContent }) => textContent);
    expect(order.at(-1)).toBe('Brot');
  });

  test.each([
    ['de', de],
    ['en', en],
  ] as const)('say what to do when there is none, and when the core is too old (%s)', async (language, strings) => {
    const pebbo = await openLists([], language);
    expect(screen.getByText(strings.lists.emptyTitle)).toBeDefined();
    pebbo.entries = undefined;
    fireEvent.click(button(strings.tabs.memories));
    fireEvent.click(button(strings.lists.title));
    expect(await screen.findByText(strings.errors.outdated)).toBeDefined();
  });
});

describe('changing an entry', () => {
  test('ticks it off and opens it again', async () => {
    const pebbo = await openLists([listEntry(1)]);
    await tapOnceFree('Abhaken: Milch');
    expect(await screen.findByRole('button', { name: 'Wieder öffnen: Milch' })).toBeDefined();
    expect(announced.at(-1)).toBe(texts.ticked);
    await tapOnceFree('Wieder öffnen: Milch');
    expect(await screen.findByRole('button', { name: 'Abhaken: Milch' })).toBeDefined();
    expect(pebbo.entryChanges).toEqual([{ done: true }, { done: false }]);
  });

  test('changes the text and the day', async () => {
    const pebbo = await openLists([listEntry(1, { due: '2027-01-15' })]);
    await tapOnceFree('Ändern: Milch');
    expect((screen.getByLabelText(texts.day) as HTMLInputElement).value).toBe('15.01.2027');
    type(texts.day, '31.2.2027');
    await tapOnceFree('Speichern');
    expect(screen.getByText(texts.dayWrong)).toBeDefined();
    expect(sent(pebbo)).toEqual([]);

    type('Text', ' Hafermilch ');
    type(texts.day, '1.2.2027');
    await tapOnceFree('Speichern');
    expect(await screen.findByText('Hafermilch')).toBeDefined();
    expect(screen.queryByLabelText('Text')).toBeNull();
    await tapOnceFree('Ändern: Hafermilch');
    type(texts.day, '');
    await tapOnceFree('Speichern');
    expect(await screen.findByText('Liste «Einkauf»')).toBeDefined();
    expect(pebbo.entryChanges).toEqual([
      { text: 'Hafermilch', due: '2027-02-01' },
      { text: 'Hafermilch', due: null },
    ]);
  });

  test.each([
    ['de', 'Abhaken: Milch', undefined],
    ['en', 'Tick off: Milch', undefined],
    ['de', 'Ändern: Milch', 'Speichern'],
    ['en', 'Change: Milch', 'Save'],
  ] as const)('sends two quick taps once (%s, %s)', async (language, name, save) => {
    const pebbo = await openLists([listEntry(1)], language);
    if (save) await tapOnceFree(name);
    const target = button(save ?? name);
    // Both come before the screen could show that the first one counts.
    act(() => {
      target.click();
      target.click();
    });
    await settle();
    await waitFor(() => expect(sent(pebbo)).toHaveLength(1));
    expect(screen.queryByText({ de, en }[language].errors.changed)).toBeNull();
    if (save) await waitFor(() => expect(screen.queryByRole('button', { name: save })).toBeNull());
    expect(sent(pebbo)).toHaveLength(1);
  });

  test('removes it only after a yes', async () => {
    const pebbo = await openLists([listEntry(1)]);
    await tapOnceFree('Entfernen: Milch');
    expect([dialog.title, dialog.text]).toEqual([texts.confirm, 'Milch']);
    await answerDialog('Abbrechen');
    expect(sent(pebbo)).toEqual([]);
    await tapOnceFree('Entfernen: Milch');
    await answerDialog('Entfernen');
    expect(await screen.findByText(texts.emptyTitle)).toBeDefined();
    expect(sent(pebbo)).toEqual(['DELETE /lists/1']);
  });

  test('overwrites nothing that changed meanwhile, shows it and keeps what was typed', async () => {
    const pebbo = await openLists([listEntry(1)]);
    await tapOnceFree('Ändern: Milch');
    type('Text', 'Hafermilch');
    pebbo.entries = [listEntry(1, { text: 'Vollmilch', version: 'v2' })];
    await tapOnceFree('Speichern');
    expect(await screen.findByText('Vollmilch')).toBeDefined();
    expect(screen.getByRole('alert').textContent).toBe(de.errors.changed);
    expect(pebbo.entryChanges).toEqual([]);

    // Now the person has seen the new state and decides for their own text.
    expect((screen.getByLabelText('Text') as HTMLInputElement).value).toBe('Hafermilch');
    await tapOnceFree('Speichern');
    expect(await screen.findByText('Hafermilch')).toBeDefined();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  test.each(['Abhaken: Milch', 'Entfernen: Milch'])('shows how it is now when «%s» came too late', async (name) => {
    const pebbo = await openLists([listEntry(1)]);
    pebbo.entries = [listEntry(1, { text: 'Vollmilch', version: 'v2' })];
    await tapOnceFree(name);
    if (name.startsWith('Entfernen')) await answerDialog('Entfernen');
    expect(await screen.findByText('Vollmilch')).toBeDefined();
    expect(screen.getByRole('alert').textContent).toBe(de.errors.changed);
    expect(pebbo.entries).toHaveLength(1);
  });
});
