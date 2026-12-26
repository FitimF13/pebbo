import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { EndedPhonePairing, PairingEnd, PhonePairing } from '@pebbo/contracts';
import { de } from '../i18n/de';
import { en } from '../i18n/en';
import { button, clickAndConfirm, mockCore, press, refuse, renderPanel, unreachable } from '../test/core';
import type { Person } from './api';
import { Phones } from './Phones';
import { Shell } from './shell';

const people: Person[] = [
  { id: 1, name: 'Alex', role: 'owner', voice_enabled: true, voice_samples: 3, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'control centre' },
  { id: 2, name: 'Sara', role: 'adult', voice_enabled: true, voice_samples: 0, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'phone' },
];

/** A core with one phone. Its fields say what became of the code it gives out, as `GET /phones` does. */
function mockPhones({ reachable = true, identity = null as string | null } = {}) {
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
      return { ...pairing, code: '042817', addresses: ['http://192.168.1.20:8100', 'http://10.0.0.5:8100'], reachable, identity };
    },
    'DELETE /phones/pairings/11': () => {
      if (!state.pairings.some((item) => item.id === 11)) return refuse(404, 'Diese Kopplung ist nicht mehr offen.')();
      end('cancelled');
      return undefined;
    },
  });
  /** Like the core, which names the latest end last. */
  function end(reason: PairingEnd, id = 11) {
    const ending = [...state.pairings, ...state.ended].find((item) => item.id === id)!;
    state.ended = [...state.ended.filter((item) => item.id !== id), { id, person_id: ending.person_id, reason }];
    state.pairings = state.pairings.filter((item) => item.id !== id);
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
      // The core names the newest code of a person. "gone" is a code it does not know any more.
      core.state.ended = reason === 'gone' ? [] : [{ ...shown, reason }];
      await nextRefresh();
      expect(screen.queryByRole('group', { name: texts.phones.code })).toBeNull();
      expect(screen.getAllByText(texts.phones.codeEnded[reason]('Alex')).length).toBeGreaterThan(0);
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
    expect(screen.getAllByText(de.phones.codeEnded.restarted('Alex')).length).toBeGreaterThan(0);
  });

  test('a phone that used it and was not heard from again is not paired', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const core = mockPhones();
    renderPanel(<Phones people={people} />);
    await showCode();
    core.end('used');
    core.state.phones.push({ id: 6, person_id: 1, name: 'Neues Handy', created_at: 2, last_seen_at: null });
    await nextRefresh();
    expect(screen.getAllByText(de.phones.codeEnded.used('Alex')).length).toBeGreaterThan(0);
    expect(screen.getByText('Neues Handy')).toBeDefined();
    expect(screen.getByText(de.phones.unconfirmed)).toBeDefined();

    core.end('unfinished');
    core.state.phones.pop();
    await nextRefresh();
    expect(screen.getAllByText(de.phones.codeEnded.unfinished('Alex')).length).toBeGreaterThan(0);
    expect(screen.queryByText('Neues Handy')).toBeNull();

    // The message goes by itself when the core no longer names the end.
    core.state.ended = [];
    await nextRefresh();
    expect(document.querySelector('.panel .message')).toBeNull();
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
  clickAndConfirm('Code beenden: Sara');
  await core.received('DELETE', '/phones/pairings/11');
  await waitFor(() => expect(screen.queryByRole('list', { name: 'Offene Kopplungscodes' })).toBeNull());
});

describe('what the core knows is said without the page that showed the code', () => {
  test('a code that ends after the page was loaded again does not just vanish', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const core = mockPhones();
    const first = renderPanel(<Phones people={people} />);
    fireEvent.change(await screen.findByLabelText('Für'), { target: { value: '2' } });
    await showCode();
    first.unmount();
    renderPanel(<Phones people={people} />);
    await screen.findByRole('list', { name: 'Offene Kopplungscodes' });
    core.end('locked');
    await nextRefresh();
    expect(screen.queryByRole('list', { name: 'Offene Kopplungscodes' })).toBeNull();
    // On the page and in the notice that is read out.
    expect(screen.getAllByText(/falsche Versuche.*Sara/)).toHaveLength(2);
  });

  test('a lost pairing is named also while a code for someone else is shown', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const core = mockPhones();
    renderPanel(<Phones people={people} />);
    fireEvent.change(await screen.findByLabelText('Für'), { target: { value: '2' } });
    await showCode();
    core.end('used');
    core.state.phones.push({ id: 6, person_id: 2, name: 'Saras Handy', created_at: 2, last_seen_at: null });
    await nextRefresh();
    fireEvent.change(screen.getByLabelText('Für'), { target: { value: '1' } });
    await showCode();
    core.end('unfinished');
    core.state.phones.pop();
    await nextRefresh();
    expect(codeShown()).toBe(true);
    expect(screen.getAllByText(/Sara.*nicht gekoppelt/)).toHaveLength(2);
  });

  test('each reason is said once, and a message can be closed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const core = mockPhones();
    core.state.ended = [{ id: 7, person_id: 2, reason: 'expired' }];
    core.state.pairings = [{ id: 11, person_id: 1, seconds_left: 60 }, { id: 12, person_id: 2, seconds_left: 60 }];
    renderPanel(<Phones people={people} />);
    // What was over before stands there and is not read out.
    expect(await screen.findAllByText(de.phones.codeEnded.expired('Sara'))).toHaveLength(1);
    core.end('locked', 11);
    core.end('locked', 12);
    await nextRefresh();
    expect(document.querySelectorAll('.panel .message')).toHaveLength(1);
    expect(screen.getAllByText(de.phones.codeEnded.locked('Alex, Sara'))).toHaveLength(2);
    press('Meldung schliessen: Ende des Kopplungscodes, Alex, Sara');
    await nextRefresh();
    expect(document.querySelector('.panel .message')).toBeNull();
  });

  test('a code replaced elsewhere is only news to the page that showed it', async () => {
    const core = mockPhones();
    core.state.ended = [{ id: 7, person_id: 2, reason: 'replaced' }];
    core.state.pairings = [{ id: 11, person_id: 2, seconds_left: 60 }];
    renderPanel(<Phones people={people} />);
    await screen.findByRole('list', { name: 'Offene Kopplungscodes' });
    expect(document.querySelector('.panel .message')).toBeNull();
  });

  test('after a restart nothing is left of a phone that had used the code but not confirmed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const core = mockPhones();
    renderPanel(<Phones people={people} />);
    fireEvent.change(await screen.findByLabelText('Für'), { target: { value: '2' } });
    await showCode();
    core.end('used');
    await nextRefresh();
    expect(screen.getAllByText(/Ein Handy hat den Kopplungscode.*benutzt\.$/).length).toBeGreaterThan(0);
    // The core does not know the code any more, but it removed the phone and says so.
    core.state.ended = [{ id: 99, person_id: 2, reason: 'unfinished' }];
    await nextRefresh();
    expect(screen.queryByText(/Ein Handy hat den Kopplungscode.*benutzt\.$/)).toBeNull();
    expect(screen.getAllByText(/Sara.*nicht gekoppelt/)).toHaveLength(2);
  });
});

describe('a code the core does not know any more', () => {
  async function forgotten() {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const core = mockPhones();
    const view = renderPanel(<Phones people={people} />);
    await showCode();
    core.state.pairings = [];
    await nextRefresh();
    expect(message()).toBe(de.phones.codeEnded.gone('Alex'));
    return { core, ...view };
  }
  const message = () => document.querySelector('.panel .message p')?.textContent;

  test('is named for ten minutes, like one the core knows', async () => {
    await forgotten();
    await act(() => vi.advanceTimersByTimeAsync(9 * 60_000));
    expect(message()).toBeDefined();
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(message()).toBeUndefined();
  });

  test('does not hide what became of a later code of the same person', async () => {
    const { core } = await forgotten();
    core.state.pairings = [{ id: 20, person_id: 1, seconds_left: 600 }];
    await nextRefresh();
    expect(message()).toBeUndefined();
    core.end('locked', 20);
    await nextRefresh();
    expect(message()).toBe(de.phones.codeEnded.locked('Alex'));
  });

  test('does not hide what became of a code of someone else', async () => {
    const { core } = await forgotten();
    core.state.pairings = [{ id: 20, person_id: 2, seconds_left: 600 }];
    await nextRefresh();
    core.end('locked', 20);
    await nextRefresh();
    const messages = [...document.querySelectorAll('.panel .message p')].map((item) => item.textContent);
    expect(messages).toEqual([de.phones.codeEnded.locked(people[1]!.name), de.phones.codeEnded.gone('Alex')]);
  });

  test('is not named for someone else who got the number of the person', async () => {
    const { rerender } = await forgotten();
    rerender(
      <Shell>
        <Phones people={[{ ...people[0]!, name: 'Tom' }, people[1]!]} />
      </Shell>,
    );
    expect(message()).toBeUndefined();
  });
});

test('removes a paired phone after asking', async () => {
  const core = mockPhones();
  renderPanel(<Phones people={people} />);

  await screen.findByText('Alex iPhone');
  clickAndConfirm('Entkoppeln: Alex iPhone');
  await core.received('DELETE', '/phones/5');
});

test('the QR code carries the identity as soon as Pebbo has one', async () => {
  // The code is drawn as squares, so a longer link shows in the drawing.
  const drawn = async (identity: string | null) => {
    mockPhones({ identity });
    const view = renderPanel(<Phones people={people} />);
    await showCode();
    const html = screen.getByRole('img', { name: 'QR-Code zum Koppeln für Alex' }).outerHTML;
    view.unmount();
    return html;
  };
  expect((await drawn('0'.repeat(64))).length).toBeGreaterThan((await drawn(null)).length);
});
