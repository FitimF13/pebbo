// @vitest-environment jsdom
/** The person's routines on the phone: what they see, and that a tap counts once, for the version shown. */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import type { AppRoutine } from '@pebbo/contracts';
import { announced, answerDialog, button, dialog, FakePebbo, openTab, routine, settle, startApp, tapOnceFree } from './test/phone';
import { de } from './i18n/de';
import { en } from './i18n/en';

const texts = de.routines;
const PAUSE = 'Pausieren: Guten Morgen';
const RESUME = 'Fortsetzen: Guten Morgen';
const REMOVE = 'Löschen: Guten Morgen';

async function openRoutines(list: AppRoutine[] | undefined, language: 'de' | 'en' = 'de') {
  const pebbo = new FakePebbo();
  pebbo.routines = list;
  await startApp({ pebbo, language });
  const strings = { de, en }[language];
  openTab(strings.tabs.reminders);
  fireEvent.click(button(strings.routines.title));
  await settle();
  return pebbo;
}

const sent = (pebbo: FakePebbo) => pebbo.calls.filter((call) => !call.startsWith('GET'));

describe('the list', () => {
  test('shows what each does, its state and its last run', async () => {
    const at = new Date();
    at.setHours(7, 0, 0, 0);
    const run = (result: string) => ({ started_at: at.getTime() / 1000, result }) as AppRoutine['last_run'];
    await openRoutines([
      routine(1, { last_run: run('done') }),
      routine(2, { name: 'Pflanzen', status: 'paused', last_run: run('cooldown'), person: { id: 3, name: 'Jonas' } }),
      routine(3, { name: 'Tor', status: 'waiting', resume: 'approval' }),
      routine(4, { name: 'Lampe', last_run: run('new-result') }),
    ]);
    expect(screen.getAllByText('Jeden Tag um 07:00 sage ich «Guten Morgen».')).toHaveLength(4);
    for (const text of [
      texts.lastRun('Heute, 07:00', 'ausgeführt'),
      texts.lastRun('Heute, 07:00', texts.results.cooldown),
      texts.lastRun('Heute, 07:00', texts.otherResult),
      texts.never,
      texts.taughtBy('Jonas'),
      texts.states.paused,
      texts.states.waiting,
    ]) {
      expect(screen.getByText(text)).toBeDefined();
    }
    // The one that waits for the owner can only be deleted.
    expect(screen.queryByRole('button', { name: /^(Pausieren|Fortsetzen): Tor/ })).toBeNull();
    expect(button('Löschen: Tor')).toBeDefined();
  });

  test('says that a step is blocked instead of calling the routine active', async () => {
    await openRoutines([routine(1, { blocked: true })]);
    expect(screen.getByText(texts.blocked)).toBeDefined();
    expect(screen.queryByText(texts.states.active)).toBeNull();
  });

  test('offers no resuming that the core would refuse, and says who can', async () => {
    await openRoutines([
      routine(1, { status: 'paused', resume: 'owner' }),
      routine(2, { status: 'paused', resume: 'approval' }),
    ]);
    expect(screen.queryByRole('button', { name: /^Fortsetzen/ })).toBeNull();
    expect(screen.getByText(texts.needs.owner)).toBeDefined();
    expect(screen.getByText(texts.needs.approval)).toBeDefined();
  });

  test.each([
    ['de', de],
    ['en', en],
  ] as const)('leads to the chat when there is none, and says when the core is too old (%s)', async (language, strings) => {
    const pebbo = await openRoutines([], language);
    expect(screen.getByText(strings.routines.emptyTitle)).toBeDefined();
    pebbo.routines = undefined;
    fireEvent.click(button(strings.tabs.reminders));
    fireEvent.click(button(strings.routines.title));
    expect(await screen.findByText(strings.errors.outdated)).toBeDefined();
    fireEvent.click(button(strings.tabs.reminders));
    // Reminders do not need the newer core.
    expect(await screen.findByText(strings.reminders.emptyTitle)).toBeDefined();
  });
});

describe('changing one', () => {
  test('pauses and resumes with one tap each', async () => {
    const pebbo = await openRoutines([routine(1)]);
    await tapOnceFree(PAUSE);
    expect(await screen.findByRole('button', { name: RESUME })).toBeDefined();
    expect(announced.at(-1)).toBe(texts.done.pause);
    await tapOnceFree(RESUME);
    expect(await screen.findByRole('button', { name: PAUSE })).toBeDefined();
    expect(announced.at(-1)).toBe(texts.done.resume);
    expect(sent(pebbo)).toEqual(['POST /routines/1/status', 'POST /routines/1/status']);
  });

  test('deletes only after a yes', async () => {
    const pebbo = await openRoutines([routine(1)]);
    await tapOnceFree(REMOVE);
    expect([dialog.title, dialog.text]).toEqual([texts.confirm, 'Guten Morgen']);
    await answerDialog('Abbrechen');
    expect(sent(pebbo)).toEqual([]);
    await tapOnceFree(REMOVE);
    await answerDialog('Löschen');
    expect(await screen.findByText(texts.emptyTitle)).toBeDefined();
    expect(sent(pebbo)).toEqual(['DELETE /routines/1?version=v1']);
  });

  test.each([
    ['changed', [routine(1, { version: 'v2', description: 'Neu.' })], 'Neu.'],
    ['deleted', [], texts.emptyTitle],
  ])('does nothing to one that was %s meanwhile, and shows how it is now', async (_, now, shown) => {
    const pebbo = await openRoutines([routine(1)]);
    pebbo.routines = now;
    await tapOnceFree(PAUSE);
    expect(await screen.findByText(shown)).toBeDefined();
    expect(screen.getByRole('alert').textContent).toBe(de.errors.changed);
    expect(announced.at(-1)).toBe(de.errors.changed);
    expect(pebbo.routines).toEqual(now);
  });

  test.each([
    ['a refusal', 403, de.errors.notAllowed],
    ['an answer that is lost', 0, de.errors.offline],
  ])('after %s it asks for the state and sends nothing twice', async (_, status, message) => {
    const pebbo = await openRoutines([routine(1)]);
    const answer = pebbo.fetch;
    pebbo.fetch = async (url, init) => {
      if (init?.method !== 'POST') return answer(url, init);
      if (status) {
        pebbo.calls.push('POST refused');
        return Response.json({}, { status });
      }
      await answer(url, init);
      throw new TypeError('Network request failed');
    };
    await tapOnceFree(PAUSE);
    expect((await screen.findByRole('alert')).textContent).toBe(message);
    // What was lost had arrived, and the list shows it.
    await waitFor(() => expect(button(status ? PAUSE : RESUME)).toBeDefined());
    expect(sent(pebbo)).toHaveLength(1);
  });

  test('several taps count once', async () => {
    const pebbo = await openRoutines([routine(1)]);
    for (let tap = 0; tap < 3; tap += 1) fireEvent.click(button(PAUSE));
    await screen.findByRole('button', { name: RESUME });
    expect(sent(pebbo)).toHaveLength(1);
  });
});
