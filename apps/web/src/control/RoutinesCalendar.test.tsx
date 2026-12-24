import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, test } from 'vitest';
import { button, clickAndConfirm, confirm, mockCore, press, refuse, renderPanel } from '../test/core';
import type { Person } from './api';
import { Calendar } from './Calendar';
import { Routines } from './Routines';

const people: Person[] = [
  { id: 1, name: 'Alex', role: 'owner', voice_enabled: true, voice_samples: 3 },
  { id: 2, name: 'Mia', role: 'child', voice_enabled: true, voice_samples: 1 },
];

const routine = {
  person_id: 1,
  text: '',
  needs_owner: false,
  waiting_for_owner: false,
  cooldown_minutes: 15,
  daily_limit: 6,
  created_at: 0,
  last_run_at: null,
};

const responses: Record<string, unknown> = {
  '/routines': [
    { ...routine, id: 1, version: 'morning-1', name: 'Guten Morgen', status: 'active', description: 'Jeden Tag um 07:00 sage ich «Guten Morgen».' },
    {
      ...routine,
      id: 2,
      version: 'arrival-1',
      person_id: 2,
      name: 'Alex kommt',
      status: 'draft',
      needs_owner: true,
      waiting_for_owner: true,
      description: 'Wenn Alex heimkommt, sage ich «Hallo».',
    },
  ],
  '/routine-runs': [
    {
      id: 5,
      routine_id: 1,
      started_at: 0,
      trigger: 'Jeden Tag um 07:00',
      conditions: [{ text: 'gerade keine Ruhezeit ist', ok: true }],
      actions: [{ text: 'sage ich «Guten Morgen»', ok: true, outcome: 'spoken' }],
      result: 'done',
      dry_run: false,
    },
  ],
  'POST /routines/1/test': { say: 'Wenn «Guten Morgen» jetzt liefe, würde ich «Guten Morgen» sagen.', run: {} },
  '/calendar/events?days=14': [
    { event_id: 3, person_id: 1, source_id: null, title: 'Zahnarzt', start: 1795500000, end: null, all_day: false, recurring: false },
    { event_id: 4, person_id: null, source_id: 8, title: 'Schulfest', start: 1795500000, end: null, all_day: true, recurring: false },
  ],
  '/calendar/sources': [
    {
      id: 8,
      person_id: null,
      name: 'Schule',
      host: 'cal.example.test',
      external: true,
      allow_external: false,
      last_synced_at: null,
      last_error: null,
    },
  ],
};

test('lists routines, approves, pauses, tries and shows the run log', async () => {
  const core = mockCore(responses);
  renderPanel(<Routines people={people} />);

  expect(await screen.findByText('Jeden Tag um 07:00 sage ich «Guten Morgen».')).toBeDefined();
  expect(screen.getByText('Wartet auf Freigabe')).toBeDefined();
  expect(screen.getByText(/Mia · braucht die Freigabe des Besitzers/)).toBeDefined();

  fireEvent.click(button('Freigeben: Alex kommt'));
  await core.received('POST', '/routines/2/status', { status: 'active', version: 'arrival-1' });
  fireEvent.click(button('Pausieren: Guten Morgen'));
  await core.received('POST', '/routines/1/status', { status: 'paused', version: 'morning-1' });
  fireEvent.click(button('Testen: Guten Morgen'));
  expect(await screen.findByText('Wenn «Guten Morgen» jetzt liefe, würde ich «Guten Morgen» sagen.')).toBeDefined();

  const log = button('Verlauf: Guten Morgen');
  expect(log.getAttribute('aria-expanded')).toBe('false');
  fireEvent.click(log);
  expect(log.getAttribute('aria-expanded')).toBe('true');
  const runs = screen.getByRole('list', { name: 'Verlauf' });
  expect(runs.textContent).toContain('Ausgeführt');
  expect(runs.textContent).toContain('Aktion: sage ich «Guten Morgen» (gesprochen)');

  clickAndConfirm('Löschen: Guten Morgen');
  await core.received('DELETE', '/routines/1?version=morning-1');
});

test('pausing, resuming and approving keep the keyboard focus', async () => {
  const routines = (responses['/routines'] as { id: number; status: string; waiting_for_owner: boolean }[]).map((item) => ({ ...item }));
  const set = (index: number, status: string) => () => {
    Object.assign(routines[index]!, { status, waiting_for_owner: false });
    return routines[index];
  };
  const core = mockCore({ ...responses, '/routines': () => routines, 'POST /routines/1/status': set(0, 'paused'), 'POST /routines/2/status': set(1, 'active') });
  renderPanel(<Routines people={people} />);
  await screen.findByText('Wartet auf Freigabe');

  press('Pausieren: Guten Morgen');
  const resume = await screen.findByRole('button', { name: 'Fortsetzen: Guten Morgen' });
  expect(document.activeElement).toBe(resume);
  // The second click of a double click was meant for "pause".
  fireEvent.click(resume, { detail: 2 });
  expect(core.calls.filter((call) => call.method === 'POST')).toHaveLength(1);
  core.answers['POST /routines/1/status'] = set(0, 'active');
  fireEvent.click(resume);
  await waitFor(() => expect(document.activeElement).toBe(button('Pausieren: Guten Morgen')));

  // Approving is over for good, so the focus stays with the routine.
  press('Freigeben: Alex kommt');
  await waitFor(() => expect(screen.queryByText('Wartet auf Freigabe')).toBeNull());
  await waitFor(() => expect(document.activeElement).toBe(screen.getByText(/^Alex kommt/).closest('li')));
});

test('decides about the version that was shown and says when it is out of date', async () => {
  const [shown] = responses['/routines'] as object[];
  const replaced = { ...shown, version: 'evening-1', name: 'Guten Abend', created_at: 5, description: 'Jeden Tag um 20:00 sage ich «Guten Abend».' };
  let listed = shown;
  const outdated = refuse(409, 'Diese Ansicht der Routine ist nicht mehr aktuell. Lies sie noch einmal und entscheide dann.');
  const core = mockCore({ ...responses, '/routines': () => [listed], 'DELETE /routines/1?version=morning-1': outdated });
  renderPanel(<Routines people={people} />, 'en');
  await screen.findByText('Jeden Tag um 07:00 sage ich «Guten Morgen».');

  // Another routine gets the number while the question about the first one is open.
  press('Delete: Guten Morgen');
  listed = replaced;
  confirm('Delete');

  expect(await screen.findByText('This view of the routine is out of date. Read it again and then decide.')).toBeDefined();
  expect(await screen.findByText('Jeden Tag um 20:00 sage ich «Guten Abend».')).toBeDefined();
  expect(core.calls.filter((call) => call.method === 'DELETE').map((call) => call.url)).toEqual(['/routines/1?version=morning-1']);
  clickAndConfirm('Delete: Guten Abend');
  await core.received('DELETE', '/routines/1?version=evening-1');
});

test('explains in English why a calendar could not be read', async () => {
  const source = (responses['/calendar/sources'] as object[])[0]!;
  mockCore({
    ...responses,
    '/calendar/sources': [
      { ...source, id: 1, last_error: 'HTTP Error 404: Not Found' },
      { ...source, id: 2, last_error: '<urlopen error [Errno 111] Connection refused>' },
      { ...source, id: 3, last_error: 'Etwas ganz Neues.' },
    ],
  });
  renderPanel(<Calendar people={people} />, 'en');
  expect((await screen.findByText(/The server answers with error 404\./)).textContent).toBe('Error: The server answers with error 404.');
  expect(screen.getByText(/The server cannot be reached\./)).toBeDefined();
  expect(screen.getByText('Etwas ganz Neues.').lang).toBe('de');
});

test('marks what Pebbo wrote in German when the interface is English', async () => {
  mockCore(responses);
  renderPanel(<Routines people={people} />, 'en');
  expect((await screen.findByText('Jeden Tag um 07:00 sage ich «Guten Morgen».')).closest('[lang]')?.getAttribute('lang')).toBe('de');
  expect(screen.getByText('Waiting for approval')).toBeDefined();
  fireEvent.click(button('History: Guten Morgen'));
  const runs = screen.getByRole('list', { name: 'History' });
  expect(runs.textContent).toContain('Action: sage ich «Guten Morgen» (spoken)');
  expect(within(runs).getByText('sage ich «Guten Morgen»').lang).toBe('de');
});

test('explains empty routines and calendars', async () => {
  mockCore();
  renderPanel(
    <>
      <Routines people={people} />
      <Calendar people={people} />
    </>,
  );
  expect(await screen.findByText('Noch keine Routinen')).toBeDefined();
  expect(await screen.findByText('Keine Termine in den nächsten zwei Wochen.')).toBeDefined();
  expect(screen.getByText('Noch keine Kalender abonniert.')).toBeDefined();
});

test('shows appointments and keeps external calendars off until allowed', async () => {
  const core = mockCore(responses);
  renderPanel(<Calendar people={people} />);

  expect(await screen.findByText('Zahnarzt')).toBeDefined();
  expect(screen.getByText('Ganztägig')).toBeDefined();
  expect(screen.getByText('Haushalt · abonniert')).toBeDefined();
  // Subscribed appointments are read-only.
  expect(screen.queryByRole('button', { name: 'Löschen: Schulfest' })).toBeNull();
  expect(button('Abgleichen: Schule').disabled).toBe(true);
  expect(screen.getByText(/cal.example.test · ausserhalb des Heimnetzes/)).toBeDefined();

  fireEvent.click(screen.getByRole('switch', { name: 'Externen Host erlauben: cal.example.test' }));
  await core.received('PATCH', '/calendar/sources/8', { allow_external: true });

  fireEvent.change(screen.getByLabelText('Was'), { target: { value: 'Coiffeur' } });
  fireEvent.change(screen.getByLabelText('Datum'), { target: { value: '2026-12-24' } });
  fireEvent.change(screen.getByLabelText(/^Zeit/), { target: { value: '09:30' } });
  fireEvent.click(button('Eintragen'));
  await core.received('POST', '/calendar/events', { person_id: 1, title: 'Coiffeur', start: '2026-12-24T09:30' });

  clickAndConfirm('Löschen: Zahnarzt');
  await core.received('DELETE', '/calendar/events/3');
});
