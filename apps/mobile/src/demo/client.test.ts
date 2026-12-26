import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { myMessage } from '../chat';
import { de } from '../i18n/de';
import { en } from '../i18n/en';
import type { Strings } from '../i18n/de';
import { createDemoClient, FIRST_DUE_MS } from './client';

vi.mock('expo', () => ({ uuid: { v4: () => crypto.randomUUID() } }));

const START = new Date(2026, 11, 30, 23, 30).getTime();

beforeEach(() => void vi.useFakeTimers({ now: START }));
afterEach(() => void vi.useRealTimers());

const texts = (entries: { text: string }[]) => entries.map((entry) => entry.text);

describe('the made-up Pebbo of the demo', () => {
  test.each([
    ['de', de],
    ['en', en],
  ])('has a fixed answer for every suggestion of the chat (%s)', async (_, strings) => {
    const client = createDemoClient(() => strings);
    const [today, parcel, coffee] = strings.chat.suggestions;
    const { reminders, memories, answers } = strings.demo;

    expect((await client.chat(myMessage(today))).answer).toBe(answers.example(answers.today(reminders.water)));
    expect((await client.chat(myMessage(parcel))).actions).toEqual([answers.parcelDone]);
    expect((await client.chat(myMessage(coffee))).actions).toEqual([answers.coffeeDone]);

    const added = (await client.reminders()).find((reminder) => reminder.text === reminders.parcel);
    expect(new Date((added?.due_at ?? 0) * 1000)).toEqual(new Date(2026, 11, 31, 8));
    expect(texts(await client.memories())).toContain(memories.coffee);
  });

  test('does the same thing only once, and again after it was undone', async () => {
    const client = createDemoClient(() => de);
    const [, parcel, coffee] = de.chat.suggestions;
    for (const text of [parcel, coffee]) await client.chat(myMessage(text));
    // Capitals and the mark at the end do not matter.
    expect(await client.chat(myMessage(` ${parcel.toUpperCase()}! `))).toMatchObject({
      answer: 'Beispielantwort: Die Erinnerung habe ich schon.',
      actions: [],
    });
    expect((await client.chat(myMessage(coffee))).actions).toEqual([]);

    const reminder = (await client.reminders()).find(({ text }) => text === 'Paket');
    await client.cancelReminder(reminder!.id);
    const memory = (await client.memories()).find(({ text }) => text === 'Trinkt Kaffee ohne Zucker');
    await client.changeMemory(memory!, 'Trinkt Tee');
    expect(texts(await client.memories())).toContain('Trinkt Tee');
    await client.deleteMemory(memory!.id);
    expect(texts(await client.reminders())).not.toContain('Paket');
    expect(texts(await client.memories())).not.toContain('Trinkt Kaffee ohne Zucker');
    expect((await client.chat(myMessage(parcel))).actions).toHaveLength(1);
    expect((await client.chat(myMessage(coffee))).actions).toHaveLength(1);
  });

  test('says that no model runs when it has no example, and does nothing', async () => {
    const client = createDemoClient(() => de);
    const before = [await client.reminders(), await client.memories()];
    const reply = await client.chat(myMessage('Schalte das Licht aus'));
    expect(reply.answer).toMatch(/^In der Demo läuft kein Sprachmodell/);
    expect(reply.actions).toEqual([]);
    expect([await client.reminders(), await client.memories()]).toEqual(before);
  });

  test('moves a reminder from the open ones to the due ones until it was seen', async () => {
    const client = createDemoClient(() => de);
    expect(await client.notifications()).toEqual([]);
    vi.setSystemTime(START + FIRST_DUE_MS);
    const due = await client.notifications();
    expect(texts(due)).toEqual(['Ein Glas Wasser trinken']);
    expect(texts(await client.reminders())).toEqual(['Pflanzen giessen']);
    await client.acknowledge(due.map(({ id }) => id));
    expect(await client.notifications()).toEqual([]);
    expect(texts(await client.reminders())).toEqual(['Pflanzen giessen']);
  });

  test('has lists that can be ticked off, changed and emptied', async () => {
    const client = createDemoClient(() => de);
    const [bread, , books] = await client.lists();
    expect([bread!.list, bread!.text, books!.kind]).toEqual(['Einkauf', 'Brot', 'task']);
    expect((await client.changeListEntry(bread!, { done: true })).done).toBe(true);
    await client.changeListEntry(books!, { text: 'Bücher holen', due: '2027-01-15' });
    expect((await client.lists())[2]).toMatchObject({ text: 'Bücher holen', due: '2027-01-15', done: false });
    for (const entry of await client.lists()) await client.removeListEntry(entry);
    expect(await client.lists()).toEqual([]);
  });

  test('says what is on today, also when it is due, and not what comes tomorrow', async () => {
    const client = createDemoClient(() => en);
    const ask = async () => (await client.chat(myMessage('what is on today'))).answer;
    vi.setSystemTime(START + FIRST_DUE_MS);
    expect(await ask()).toBe('Example answer: On today: Drink a glass of water.');
    await client.acknowledge((await client.notifications()).map(({ id }) => id));
    expect(texts(await client.reminders())).toEqual(['Water the plants']);
    expect(await ask()).toBe('Example answer: Nothing is on today.');
  });

  test('shows its entries in the language of the moment', async () => {
    let strings: Strings = de;
    const client = createDemoClient(() => strings);
    strings = en;
    expect(texts(await client.reminders())).toEqual(['Drink a glass of water', 'Water the plants']);
    expect(texts(await client.memories())).toEqual(['Likes peppermint tea', 'Enjoys watching birds']);
    expect((await client.routines()).map(({ name }) => name)).toEqual(['Good morning', 'Plants']);
  });

  test('has routines to pause, resume and delete', async () => {
    const client = createDemoClient(() => de);
    const [morning, plants] = await client.routines();
    expect([morning?.status, plants?.status]).toEqual(['active', 'paused']);
    expect(morning?.last_run?.result).toBe('done');
    expect((await client.setRoutine(plants!, 'active')).status).toBe('active');
    await client.deleteRoutine(morning!);
    expect((await client.routines()).map(({ name, status }) => [name, status])).toEqual([['Pflanzen', 'active']]);
  });
});
