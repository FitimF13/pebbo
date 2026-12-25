import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { EndedPhonePairing, PairingEnd, PhonePairing } from '@pebbo/contracts';
import { de } from '../i18n/de';
import { en } from '../i18n/en';
import { button, clickAndConfirm, mockCore, press, refuse, renderPanel, unreachable } from '../test/core';
import type { Person } from './api';
import { Phones } from './Phones';

const people: Person[] = [
  { id: 1, name: 'Alex', role: 'owner', voice_enabled: true, voice_samples: 3 },
  { id: 2, name: 'Sara', role: 'adult', voice_enabled: true, voice_samples: 0 },
];

/** A core with one phone. Its fields say what became of the code it gives out, as `GET /phones` does. */
function mockPhones({ reachable = true } = {}) {
  const state = {
    pairings: [] as PhonePairing[],
    ended: [] as EndedPhonePairing[],
    phones: [{ id: 5, person_id: 1, name: 'Alex iPhone', created_at: 0, last_seen_at: 1 as number | null }],
  };
  let id = 10;
  const core = mockCore({
    '/phones': () => state,
    'POST /phones/pairings': ({ body }: { body?: unknown }) => {
      const { person_id } = body as { person_id: number };
      const pairing = { id: ++id, person_id, seconds_left: 600 };
      state.pairings = [...state.pairings.filter((item) => item.person_id !== person_id), pairing];
      return { ...pairing, code: '042817', addresses: ['http://192.168.1.20:8100', 'http://10.0.0.5:8100'], reachable };
    },
    'DELETE /phones/pairings/11': () => {
      if (!state.pairings.some((item) => item.id === 11)) return refuse(404, 'Diese Kopplung ist nicht mehr offen.')();
      end('cancelled');
      return undefined;
    },
  });
  function end(reason: PairingEnd) {
    state.ended = [{ id: 11, person_id: 1, reason }];
    state.pairings = state.pairings.filter((item) => item.id !== 11);
  }
  return Object.assign(core, { state, end });
}

const codeShown = () => screen.queryByRole('group', { name: 'Kopplungscode' }) !== null;
/** Lets the page ask the core again. */
const nextRefresh = () => act(() => vi.advanceTimersByTimeAsync(3000));

async function showCode() {
  fireEvent.click(await screen.findByRole('button', { name: 'Code erstellen' }));
  await screen.findByRole('group', { name: 'Kopplungscode' });
}

afterEach(() => vi.useRealTimers());

test('creates a pairing for a person and shows the code with a local QR code', async () => {
  // Anything but the core would fail here, a QR service too.
  const core = mockPhones();
  renderPanel(<Phones people={people} />);

  expect(await screen.findByText('Alex iPhone')).toBeDefined();
  fireEvent.change(screen.getByLabelText('Für'), { target: { value: '2' } });
  fireEvent.click(button('Code erstellen'));

  expect((await screen.findByRole('group', { name: 'Kopplungscode' })).textContent).toBe('042 817');
  expect(screen.getByRole('img', { name: 'QR-Code zum Koppeln für Sara' })).toBeDefined();
  expect(screen.getByText('Gültig noch 10 Minuten. Der Code geht nur einmal.')).toBeDefined();
  await core.received('POST', '/phones/pairings', { person_id: 2 });
  expect(screen.queryByRole('note')).toBeNull();

  fireEvent.change(screen.getByLabelText('Adresse'), { target: { value: 'http://10.0.0.5:8100' } });
  fireEvent.click(screen.getAllByRole('button', { name: 'Abbrechen' })[0]!);
  await core.received('DELETE', '/phones/pairings/11');
  expect(await screen.findByRole('button', { name: 'Code erstellen' })).toBeDefined();
});

test('the keyboard focus follows from the form to the code and back', async () => {
  mockPhones();
  renderPanel(<Phones people={people} />);
  await screen.findByText('Alex iPhone');
  fireEvent.change(screen.getByLabelText('Für'), { target: { value: '2' } });
  press('Code erstellen');
  // Named after the person and described by the code, so a screen reader says both.
  const card = await screen.findByRole('group', { name: 'Code für Sara' });
  await waitFor(() => expect(document.activeElement).toBe(card));
  expect(document.getElementById(card.getAttribute('aria-describedby')!)?.textContent).toBe('042 817');

  press('Abbrechen');
  await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText('Für')));
});

test('warns when phones cannot reach the core', async () => {
  mockPhones({ reachable: false });
  renderPanel(<Phones people={people} />);

  fireEvent.click(await screen.findByRole('button', { name: 'Code erstellen' }));
  expect((await screen.findByRole('note')).textContent).toContain('PEBBO_HOST=0.0.0.0');
});

describe('a code that is over', () => {
  test.each([
    ['de', de],
    ['en', en],
  ] as const)('says why in the language %s, and offers a new code without creating one', async (language, texts) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const core = mockPhones();
    renderPanel(<Phones people={people} />, language);
    for (const reason of Object.keys(texts.phones.codeEnded) as (PairingEnd | 'gone')[]) {
      fireEvent.click(await screen.findByRole('button', { name: texts.phones.createCode }));
      await screen.findByRole('group', { name: texts.phones.code });
      const shown = core.state.pairings.at(-1)!;
      core.state.pairings = [];
      // "gone" is a code the core does not know any more.
      if (reason !== 'gone') core.state.ended = [...core.state.ended, { ...shown, reason }];
      await nextRefresh();
      expect(screen.queryByRole('group', { name: texts.phones.code })).toBeNull();
      expect(screen.getAllByText(texts.phones.codeEnded[reason]).length).toBeGreaterThan(0);
      expect(button(texts.phones.createCode)).toBeDefined();
      const created = core.calls.filter((call) => call.method === 'POST').length;
      await nextRefresh();
      expect(core.calls.filter((call) => call.method === 'POST')).toHaveLength(created);
    }
  });

  test('the clock of the browser decides nothing', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const core = mockPhones();
    renderPanel(<Phones people={people} />);
    await showCode();
    core.state.pairings[0]!.seconds_left = 130;
    for (const offset of [24 * 3600_000, -48 * 3600_000]) {
      vi.setSystemTime(Date.now() + offset);
      await nextRefresh();
      expect(codeShown()).toBe(true);
      expect(screen.getByText('Gültig noch 3 Minuten. Der Code geht nur einmal.')).toBeDefined();
    }
  });

  test('without the core nothing is claimed, and afterwards the core says what happened', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const core = mockPhones();
    renderPanel(<Phones people={people} />);
    await showCode();
    const answer = core.answers['/phones'];
    core.answers['/phones'] = unreachable;
    await nextRefresh();
    expect(codeShown()).toBe(true);
    expect(screen.getByText(de.phones.validUnknown)).toBeDefined();
    expect(screen.queryByText(/Gültig noch/)).toBeNull();

    core.end('restarted');
    core.answers['/phones'] = answer;
    await nextRefresh();
    expect(codeShown()).toBe(false);
    expect(screen.getAllByText(de.phones.codeEnded.restarted).length).toBeGreaterThan(0);
  });

  test('a phone that used it and was not heard from again is not paired', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const core = mockPhones();
    renderPanel(<Phones people={people} />);
    await showCode();
    core.end('used');
    core.state.phones.push({ id: 6, person_id: 1, name: 'Neues Handy', created_at: 2, last_seen_at: null });
    await nextRefresh();
    expect(screen.getAllByText(de.phones.codeEnded.used).length).toBeGreaterThan(0);
    expect(screen.getByText('Neues Handy')).toBeDefined();
    expect(screen.getByText(de.phones.unconfirmed)).toBeDefined();

    core.end('unfinished');
    core.state.phones.pop();
    await nextRefresh();
    expect(screen.getAllByText(de.phones.codeEnded.unfinished).length).toBeGreaterThan(0);
    expect(screen.queryByText('Neues Handy')).toBeNull();

    // The reason stays when the core has forgotten it.
    core.state.ended = [];
    await nextRefresh();
    expect(screen.queryByText(de.phones.codeEnded.gone)).toBeNull();
  });

  test('stays on the screen while the core could not end it', async () => {
    const core = mockPhones();
    renderPanel(<Phones people={people} />);
    await showCode();
    core.answers['DELETE /phones/pairings/11'] = unreachable;
    press('Abbrechen');
    await core.received('DELETE', '/phones/pairings/11');
    expect(await screen.findByRole('alert')).toBeDefined();
    expect(codeShown()).toBe(true);
  });
});

test('after loading the page again, a code that is still open is named and can be ended', async () => {
  const core = mockPhones();
  core.state.pairings = [{ id: 11, person_id: 2, seconds_left: 61 }];
  renderPanel(<Phones people={people} />);

  const list = await screen.findByRole('list', { name: 'Offene Kopplungscodes' });
  expect(list.textContent).toContain('Code für Sara');
  expect(list.textContent).toContain('Gültig noch 2 Minuten.');
  expect(list.textContent).toContain('nur einmal');
  press('Code beenden: Sara');
  await core.received('DELETE', '/phones/pairings/11');
  await waitFor(() => expect(screen.queryByRole('list', { name: 'Offene Kopplungscodes' })).toBeNull());
});

test('removes a paired phone after asking', async () => {
  const core = mockPhones();
  renderPanel(<Phones people={people} />);

  await screen.findByText('Alex iPhone');
  clickAndConfirm('Entkoppeln: Alex iPhone');
  await core.received('DELETE', '/phones/5');
});
