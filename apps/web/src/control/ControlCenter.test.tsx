import { VOICE_TERMS } from '@pebbo/contracts';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { MESSAGES, setLanguage } from '../i18n';
import { addressOf, SECTION_GROUPS, type Section } from '../route';
import { button, clickAndConfirm, confirm, mockCore, press, refuse, unreachable } from '../test/core';
import { pebboWith } from '../test/voice';
import { wakesPebbo } from '../test/wake';
import { ControlCenter } from './ControlCenter';
import { SETTLE_MS } from './decisions';

const household = {
  '/people': [
    { id: 1, name: 'Alex', role: 'owner', voice_enabled: true, voice_samples: 3, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'control centre' },
    { id: 2, name: 'Sara', role: 'adult', voice_enabled: true, voice_samples: 0, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'phone' },
  ],
  '/voice-claims': [{ id: 7, claimed_name: 'Sara', person_id: 2, created_at: 0, outdated: false, agreed: true, candidates: [2] }],
  '/memories': [
    { id: 5, person_id: 1, kind: 'fact', text: 'Mag Kaffee ohne Zucker', source: 'said', created_at: 0, outdated: false },
    { id: 6, person_id: 1, kind: 'fact', text: 'Bruder heisst Leon', source: 'learned', created_at: 0, outdated: false },
    { id: 7, person_id: 1, kind: 'summary', text: 'Alex mag Zucker.', source: 'summary', created_at: 0, outdated: false },
    { id: 8, person_id: 1, kind: 'summary', text: 'Alex sagte: «Ich gehe ins Kino.»', source: 'quoted', created_at: 0, outdated: false },
    { id: 10, person_id: 1, kind: 'summary', text: 'Alex sagte: «Ich mag Tee.»', source: 'withdrawn', created_at: 0, outdated: false },
  ],
  '/reminders': [
    { id: 9, person_id: 1, text: 'Paket mitnehmen', due_at: new Date(2030, 0, 2, 7, 30).getTime() / 1000, due_text: 'morgen um 07:30' },
  ],
  '/phones': { phones: [], pairings: [], ended: [] },
  '/relay': { enabled: false, address: '', state: 'off', admission: '', identity: 'ready' },
  '/devices': [
    { id: 3, name: 'Wohnzimmer', board: 'esp-box-3', status: 'paired', online: true, last_seen_at: 0 },
    { id: 4, name: 'Pebbo', board: 'esp-box-3', status: 'pending', online: false, last_seen_at: null },
  ],
  '/instances': { name: 'Zuhause', address: 'http://192.168.1.10:8100', peers: [], handoffs: [] },
};

const open = (section: Section = 'people') => render(<ControlCenter section={section} pebbo={pebboWith()} />);

beforeEach(() => setLanguage('de'));

test('links directly to routines waiting for the owner from another section', async () => {
  mockCore({ ...household, '/routines': [{ needs_review: true }] });
  open();
  const notice = await screen.findByRole('link', { name: /Routinen warten/ });
  expect(notice.getAttribute('href')).toBe(addressOf('routines'));
});

test('shows people with voice status and a pending voice claim', async () => {
  const core = mockCore(household);
  open();

  expect(await screen.findByText(/^Stimme bekannt · 3 Proben/)).toBeDefined();
  expect(screen.getByText(/^Stimme noch unbekannt · zugestimmt am .* am eigenen Handy$/)).toBeDefined();
  fireEvent.click(button('Ja, das ist Sara'));
  await core.received('POST', '/voice-claims/7/confirm', { person_id: 2 });
  expect(await screen.findByText('Stimme zugeordnet: Sara.')).toBeDefined();
});

test('suggests nobody for a voice it does not know and assigns it only after a choice', async () => {
  const silent = { id: 3, name: 'Noah', role: 'adult', voice_enabled: false, voice_samples: 0, voice_status: 'off', voice_agreed_at: null, voice_agreed_via: null };
  const core = mockCore({
    '/people': [...household['/people'], silent],
    '/voice-claims': [{ id: 8, claimed_name: 'Mia', person_id: null, created_at: 0, outdated: false, agreed: true, candidates: [1, 2] }],
  });
  open();
  const choice = (await screen.findByLabelText('Person auswählen')) as HTMLSelectElement;
  expect(choice.value).toBe('');
  // Only who the core would link it to is offered, not everybody who agreed.
  expect([...choice.options].map((option) => option.text)).toEqual(['Person auswählen', 'Alex', 'Sara']);
  expect(button('Zuordnen').disabled).toBe(true);
  expect(screen.getByText(/Die Person hat selbst zugestimmt\. .* wenn du weisst, wer gesprochen hat/)).toBeDefined();

  fireEvent.change(choice, { target: { value: '2' } });
  fireEvent.click(button('Zuordnen'));
  await core.received('POST', '/voice-claims/8/confirm', { person_id: 2 });
});

test.each([
  ['named', 2],
  ['chosen', null],
])('shows the name that was said beside a %s profile with another one', async (_, person_id) => {
  const core = mockCore({
    '/people': household['/people'].map((person) => (person.id === 2 ? { ...person, name: 'Lena' } : person)),
    '/voice-claims': [{ id: 7, claimed_name: 'Lea', person_id, created_at: 0, outdated: false, agreed: true, candidates: [2] }],
  });
  open();
  const request = within(await screen.findByRole('region', { name: 'Neue Stimmen' }));
  if (person_id === null) {
    expect(request.queryByText(/Gesagt wurde/)).toBeNull();
    fireEvent.change(request.getByLabelText('Person auswählen'), { target: { value: '2' } });
  }
  const confirms = button(person_id === null ? 'Zuordnen' : 'Ja, das ist Lena');
  // Also for whoever hears the page: the button is described by it.
  const hint = document.getElementById(confirms.getAttribute('aria-describedby')!)!;
  expect(hint.textContent).toContain('Gesagt wurde «Lea», das Profil heisst «Lena».');
  fireEvent.click(confirms);
  await core.received('POST', '/voice-claims/7/confirm', { person_id: 2 });
});

test.each([
  ['de', true, /Die Person hat selbst zugestimmt/, /frühere Zustimmung/],
  ['de', false, /Es gilt die frühere Zustimmung von Sara/, /hat selbst zugestimmt/],
  ['en', true, /The person agreed themselves/, /earlier consent/],
  ['en', false, /The earlier consent of Sara applies/, /agreed themselves/],
] as const)('in %s, says where the consent of a request comes from (in it: %s)', async (language, agreed, says, not) => {
  setLanguage(language);
  mockCore({ ...household, '/voice-claims': [{ ...household['/voice-claims'][0], agreed }] });
  open();
  expect(await screen.findByText(says)).toBeDefined();
  expect(screen.queryByText(not)).toBeNull();
});

test('says nothing about a name that is the one of the profile', async () => {
  mockCore({ ...household, '/voice-claims': [{ ...household['/voice-claims'][0], claimed_name: 'sara' }] });
  open();
  expect(await screen.findByRole('button', { name: 'Ja, das ist Sara' })).toBeDefined();
  expect(screen.queryByText(/Gesagt wurde/)).toBeNull();
});

test('cannot confirm a voice for someone who did not agree to it', async () => {
  // Sara may have agreed to her voice in general. The core still would not link this one.
  mockCore({ ...household, '/voice-claims': [{ ...household['/voice-claims'][0], candidates: [] }] });
  open();
  expect(await screen.findByText(/fehlt noch die Zustimmung zur Stimmerkennung von Sara\. Geben kann sie nur die Person selbst/)).toBeDefined();
  expect(screen.queryByRole('button', { name: 'Ja, das ist Sara' })).toBeNull();
  expect(button('Ablehnen')).toBeDefined();
});

test.each([
  ['a person whose recognition is off', 2],
  ['nobody', null],
])('a request of an earlier version that names %s can only be rejected, and says why', async (_, person_id) => {
  const core = mockCore({
    '/people': household['/people'].map((person) => ({ ...person, voice_enabled: person.id !== 2 })),
    '/voice-claims': [{ id: 3, claimed_name: 'Sara', person_id, created_at: 0, outdated: true, agreed: false, candidates: [] }],
  });
  open();
  const request = within(await screen.findByRole('region', { name: 'Neue Stimmen' }));
  expect(request.getByText(/stammt aus einer früheren Version/)).toBeDefined();
  // Nothing sends the owner on a detour that ends in a refusal.
  expect(request.queryByText(/fehlt noch die Zustimmung|noch nicht eingeladen|nicht zu genau einem Profil|Ordne die Stimme/)).toBeNull();
  expect(request.queryByRole('combobox')).toBeNull();
  expect(request.getAllByRole('button').map((action) => action.textContent)).toEqual(['Ablehnen']);
  fireEvent.click(button('Ablehnen'));
  await core.received('DELETE', '/voice-claims/3');
});

test('a double click does not decide about the next voice', async () => {
  vi.useFakeTimers();
  const claims = [
    { id: 7, claimed_name: 'Sara', person_id: 2, created_at: 0, outdated: false, agreed: true, candidates: [2] },
    { id: 8, claimed_name: 'Alex', person_id: 1, created_at: 0, outdated: false, agreed: true, candidates: [1] },
  ];
  const core = mockCore({
    ...household,
    '/voice-claims': () => claims,
    'POST /voice-claims/7/confirm': () => void claims.shift(),
  });
  open();
  await act(() => vi.advanceTimersByTimeAsync(10));
  press('Ja, das ist Sara');
  fireEvent.click(button('Ja, das ist Alex'));
  await act(() => vi.advanceTimersByTimeAsync(10));
  // The next request took its place, and the second click lands on it.
  fireEvent.click(button('Ja, das ist Alex'));
  fireEvent.click(button('Ablehnen'));
  await act(() => vi.advanceTimersByTimeAsync(SETTLE_MS - 100));
  const decided = () => core.calls.filter((call) => call.method !== 'GET').map((call) => call.url);
  expect(decided()).toEqual(['/voice-claims/7/confirm']);
  // The keyboard focus moved to it, so it is read out before it can be decided.
  expect(document.activeElement?.textContent).toContain('Eine neue Stimme');

  await act(() => vi.advanceTimersByTimeAsync(200));
  fireEvent.click(button('Ja, das ist Alex'));
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(decided()).toEqual(['/voice-claims/7/confirm', '/voice-claims/8/confirm']);
});

test('asks before a person and everything about them is gone', async () => {
  const core = mockCore(household);
  open();

  fireEvent.click(await screen.findByRole('button', { name: 'Entfernen: Sara' }));
  const dialog = screen.getByRole('alertdialog', { name: /^Diese Person wirklich entfernen: Sara\?/ });
  // The core deletes all of this together with the person.
  for (const gone of ['Stimme', 'Gedächtnis', 'Erinnerungen', 'Routinen', 'Termine', 'abonnierte Kalender', 'gekoppelte Handys']) {
    expect(dialog.textContent).toContain(gone);
  }
  // The safe answer has the focus.
  expect(document.activeElement).toBe(within(dialog).getByRole('button', { name: 'Abbrechen' }));
  fireEvent.click(within(dialog).getByRole('button', { name: 'Abbrechen' }));
  await act(async () => undefined);
  expect(core.calls.every((call) => call.method === 'GET')).toBe(true);

  clickAndConfirm('Entfernen: Sara');
  await core.received('DELETE', '/people/2');
  expect(await screen.findByText('Entfernt: Sara.')).toBeDefined();
  // The owner cannot be removed at all.
  expect(screen.queryByRole('button', { name: 'Entfernen: Alex' })).toBeNull();
});

test('asks before turning voice recognition off, because the stored voice is deleted', async () => {
  const people = household['/people'].map((person) => ({ ...person }));
  const core = mockCore({
    ...household,
    '/people': () => people,
    'PATCH /people/1': () => {
      // As the core does it: off deletes the voice, on does not bring it back.
      const on = !people[0]!.voice_enabled;
      people[0] = { ...people[0]!, voice_enabled: on, voice_samples: 0, voice_status: on ? 'on' : 'off' };
      return people[0];
    },
  });
  open();
  const recognise = (await screen.findByRole('switch', { name: 'An der Stimme erkennen: Alex' })) as HTMLInputElement;

  fireEvent.click(recognise);
  expect(screen.getByRole('alertdialog').textContent).toContain('Die gespeicherte Stimme wird dabei gelöscht');
  confirm('Abbrechen');
  await act(async () => undefined);
  expect(core.calls.every((call) => call.method === 'GET')).toBe(true);
  expect(recognise.checked).toBe(true);

  fireEvent.click(recognise);
  confirm('Ausschalten');
  await core.received('PATCH', '/people/1', { voice_enabled: false });
  expect(await screen.findByText('Die Stimmerkennung ist jetzt aus für Alex.')).toBeDefined();
  await waitFor(() => expect(recognise.checked).toBe(false));

  // On again is a new consent, so the owner reads what they agree to first.
  fireEvent.click(recognise);
  expect(screen.getByRole('alertdialog').textContent).toContain('nie eine Aufnahme');
  confirm('Abbrechen');
  await act(async () => undefined);
  expect(core.calls.filter((call) => call.method === 'PATCH')).toHaveLength(1);
  fireEvent.click(recognise);
  confirm('Zustimmen');
  await core.received('PATCH', '/people/1', { voice_enabled: true, agreed_to: VOICE_TERMS });
  expect(await screen.findByText('Die Stimmerkennung ist jetzt an für Alex.')).toBeDefined();
  // Nothing is recognised again yet.
  expect(screen.getAllByText(/^Stimme noch unbekannt/)).toHaveLength(2);
});

describe('consent to voice recognition', () => {
  const off = { voice_enabled: false, voice_samples: 0, voice_status: 'off', voice_agreed_at: null, voice_agreed_via: null };
  const waiting = { ...off, voice_enabled: true, voice_samples: 4, voice_status: 'ask' };
  const people = [
    { id: 1, name: 'Alex', role: 'owner', ...waiting },
    { id: 2, name: 'Sara', role: 'adult', ...waiting },
    { id: 3, name: 'Noah', role: 'child', ...waiting },
    { id: 4, name: 'Mia', role: 'adult', ...off },
    { id: 5, name: 'Leon', role: 'child', ...off },
  ];
  const entry = (name: string) => within(screen.getByText(name, { selector: '.entry *' }).closest('li')!);

  test('the owner is offered no consent for anyone else', async () => {
    mockCore({ ...household, '/people': people, '/voice-claims': [] });
    open();
    await screen.findByText('Mia');
    const switches = screen.getAllByRole('switch', { name: /^An der Stimme erkennen/ }) as HTMLInputElement[];
    expect(switches.map((item) => [item.getAttribute('aria-label'), item.checked])).toEqual([['An der Stimme erkennen: Alex', false]]);
    expect(entry('Mia').getByText('Stimmerkennung aus. Zustimmen kann nur die Person selbst: im Gespräch oder am eigenen gekoppelten Handy.')).toBeDefined();
    expect(entry('Leon').getByText('Stimmerkennung aus. Stimmen von Kindern werden nicht gespeichert.')).toBeDefined();
    expect(entry('Sara').getByText(/keine Zustimmung festgehalten ist\. Zustimmen kann nur die Person selbst/)).toBeDefined();
    expect(entry('Noah').getByText(/werden nicht mehr verwendet/)).toBeDefined();
    // What is stored can be deleted without agreeing to it first.
    for (const name of ['Alex', 'Sara', 'Noah']) expect(button(`Stimme vergessen: ${name}`)).toBeDefined();
    expect(screen.queryByRole('button', { name: /pausieren|fortsetzen/ })).toBeNull();
  });

  test('after an update the owner agrees for their own stored voice', async () => {
    const core = mockCore({ ...household, '/people': people, '/voice-claims': [], 'PATCH /people/1': people[0] });
    open();
    fireEvent.click(await screen.findByRole('switch', { name: 'An der Stimme erkennen: Alex' }));
    expect(screen.getByRole('alertdialog').textContent).toContain('nie eine Aufnahme');
    confirm('Zustimmen');
    await core.received('PATCH', '/people/1', { voice_enabled: true, agreed_to: VOICE_TERMS });
  });

  test('the owner pauses and resumes their own voice, and nobody else’s', async () => {
    const shown = household['/people'].map((person) => ({ ...person }));
    const core = mockCore({
      ...household,
      '/people': () => shown,
      '/voice-claims': [],
      'PATCH /people/1': () => {
        shown[0] = { ...shown[0]!, voice_status: shown[0]!.voice_status === 'on' ? 'paused' : 'on' };
        return shown[0];
      },
    });
    open();
    fireEvent.click(await screen.findByRole('button', { name: 'Stimmerkennung pausieren' }));
    await core.received('PATCH', '/people/1', { voice_paused: true });
    expect(await screen.findByText('Stimmerkennung pausiert, Stimme gespeichert')).toBeDefined();
    fireEvent.click(await screen.findByRole('button', { name: 'Stimmerkennung fortsetzen' }));
    await core.received('PATCH', '/people/1', { voice_paused: false });
    expect(await screen.findByRole('button', { name: 'Stimmerkennung pausieren' })).toBeDefined();
  });

  test('a paused voice of someone else says who can resume it', async () => {
    const paused = household['/people'].map((person) => ({ ...person, voice_status: 'paused' }));
    mockCore({ ...household, '/people': paused, '/voice-claims': [] });
    open();
    expect(await screen.findByText('Stimmerkennung pausiert, Stimme gespeichert. Fortsetzen kann nur die Person selbst.')).toBeDefined();
    // Ending it stays possible, also while it is paused.
    expect(screen.getByRole('switch', { name: 'An der Stimme erkennen: Sara' })).toBeDefined();
  });

  // Pebbo tells an unknown voice none of this (core/tests/test_same_answer.py), so it has to stand here.
  test.each([
    ['de', /mehreren Personen, braucht es den eigenen vollen Namen\. Stimmen von Kindern werden nicht gespeichert\. Nach einer Ablehnung/],
    ['en', /fits several people, the person’s own full name is needed\. The voices of children are not stored\. After a rejection/],
  ] as const)('in %s, says why no request appears after an introduction', async (language, says) => {
    setLanguage(language);
    mockCore({ ...household, '/voice-claims': [] });
    open();
    expect(await screen.findByText(says)).toBeDefined();
  });

  test('a new voice without a matching profile asks for the invitation first', async () => {
    mockCore({ ...household, '/voice-claims': [{ id: 8, claimed_name: 'Quirin', person_id: null, created_at: 0, outdated: false, agreed: true, candidates: [] }] });
    open();
    expect(await screen.findByText(/nicht zu genau einem Profil\. Gibt es das Profil schon, .* mit ihrem vollen Namen/)).toBeDefined();
    expect(screen.queryByLabelText('Person auswählen')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Zuordnen' })).toBeNull();
    expect(button('Ablehnen')).toBeDefined();
  });

  test('when who may be chosen changes meanwhile, the refusal is shown and the list is read again', async () => {
    // Between showing the request and the click, Sara takes her consent back on her phone.
    let agreed = true;
    const detail = 'Diese Person hat der Stimmerkennung nicht zugestimmt. Das kann nur sie selbst, im Gespräch oder an ihrem gekoppelten Handy.';
    const nameless = { id: 8, claimed_name: 'Sara', person_id: null, created_at: 0, outdated: false, agreed: true };
    const logs = (['log', 'info', 'warn', 'error', 'debug'] as const).map((level) => vi.spyOn(console, level));
    const core = mockCore({
      ...household,
      '/people': () => household['/people'].map((person) => (person.id === 2 && !agreed ? { ...person, ...off } : person)),
      '/voice-claims': () => [{ ...nameless, candidates: agreed ? [2] : [] }],
      'POST /voice-claims/8/confirm': refuse(409, detail),
    });
    open();
    fireEvent.change(await screen.findByLabelText('Person auswählen'), { target: { value: '2' } });
    agreed = false;
    fireEvent.click(button('Zuordnen'));
    await core.received('POST', '/voice-claims/8/confirm', { person_id: 2 });

    expect(await screen.findByText(new RegExp(detail))).toBeDefined();
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Zuordnen' })).toBeNull());
    expect(screen.queryByText(/^Stimme zugeordnet/)).toBeNull();
    expect(screen.queryByLabelText('Person auswählen')).toBeNull();
    // Nothing about the voice is written where diagnostics are collected.
    for (const log of logs) {
      expect(JSON.stringify(log.mock.calls)).not.toMatch(/Sara|voice|Stimm/);
      log.mockRestore();
    }
  });
});

test('turning recognition off without a stored voice needs no question', async () => {
  const core = mockCore(household);
  open();
  fireEvent.click(await screen.findByRole('switch', { name: 'An der Stimme erkennen: Sara' }));
  await core.received('PATCH', '/people/2', { voice_enabled: false });
});

describe('taking a voice back while a new voice waits for a profile', () => {
  const WARNING = /ohne Profil, deren Anfrage noch offen ist, müssen sich danach noch einmal vorstellen/;
  const nameless = { id: 8, claimed_name: 'Mia', person_id: null, created_at: 0, outdated: false, agreed: true, candidates: [1, 2] };
  const named = { ...nameless, claimed_name: 'Sara', person_id: 2 };
  const ways = ['Stimme vergessen: Alex', 'Entfernen: Sara', 'An der Stimme erkennen: Alex'];

  async function ask(way: string, claims: unknown[]) {
    mockCore({ ...household, '/voice-claims': claims });
    open();
    await screen.findByText(/^Stimme bekannt · 3 Proben/);
    fireEvent.click(screen.queryByRole('switch', { name: way }) ?? button(way));
    return screen.getByRole('alertdialog').textContent;
  }

  test.each(ways)('%s says that the new voice has to introduce itself again', async (way) => {
    expect(await ask(way, [named, nameless])).toMatch(WARNING);
  });

  test.each(ways)('%s says nothing about it without such a request', async (way) => {
    expect(await ask(way, [named, { ...nameless, outdated: true }])).not.toMatch(WARNING);
  });

  test('turning recognition off asks even without a stored voice, but names none', async () => {
    const text = await ask('An der Stimme erkennen: Sara', [nameless]);
    expect(text).toMatch(WARNING);
    expect(text).not.toContain('gespeicherte Stimme');
  });
});

test('invites people', async () => {
  const core = mockCore(household);
  open();
  await screen.findByText(/^Stimme bekannt · 3 Proben/);
  fireEvent.change(screen.getByLabelText('Vorname'), { target: { value: ' Mia ' } });
  fireEvent.change(screen.getByLabelText('Rolle'), { target: { value: 'child' } });
  fireEvent.click(button('Einladen'));
  await core.received('POST', '/people', { name: 'Mia', role: 'child' });
  await waitFor(() => expect((screen.getByLabelText('Vorname') as HTMLInputElement).value).toBe(''));
});

test('lists memories and forgets one', async () => {
  const core = mockCore(household);
  open('memories');
  expect(await screen.findByText('Mag Kaffee ohne Zucker')).toBeDefined();
  expect(screen.getByText('Nebenbei gelernt')).toBeDefined();
  expect(within(screen.getByRole('region', { name: 'Gedächtnis: Sara' })).getByText('Noch nichts gespeichert.')).toBeDefined();
  fireEvent.click(button('Löschen: Bruder heisst Leon'));
  expect(screen.getByRole('alertdialog').textContent).toContain('«Bruder heisst Leon»');
  // Summaries could still quote it, so the core stops using them.
  expect(screen.getByRole('alertdialog').textContent).toContain('Bisherige Gesprächszusammenfassungen');
  confirm('Löschen');
  await core.received('DELETE', '/memories/6');

  fireEvent.click(button('Löschen: Alex mag Zucker.'));
  expect(screen.getByRole('alertdialog').textContent).not.toContain('Bisherige Gesprächszusammenfassungen');
});

test.each([
  ['de', 'Ändern: Mag Kaffee ohne Zucker', 'Neuer Text', 'Speichern', 'Geändert.', /wurde inzwischen geändert/],
  ['en', 'Change: Mag Kaffee ohne Zucker', 'New text', 'Save', 'Changed.', /has changed in the meantime/],
] as const)('changes a fact only as it was shown (%s)', async (language, change, field, save, done, refused) => {
  let shown = household['/memories'].map((memory) => ({ ...memory, version: 'v1' }));
  let answer: () => unknown = refuse(409, 'Dieser Eintrag wurde inzwischen geändert. Es ist nichts passiert.');
  const core = mockCore({ ...household, '/memories': () => shown, 'PATCH /memories/5': () => answer() });
  setLanguage(language);
  open('memories');
  fireEvent.click(await screen.findByRole('button', { name: change }));
  fireEvent.change(screen.getByLabelText(field), { target: { value: ' Mag Tee ' } });
  // Somebody else was faster.
  shown = shown.map((memory) => (memory.id === 5 ? { ...memory, text: 'Mag Kakao', version: 'v2' } : memory));
  fireEvent.click(button(save));
  await core.received('PATCH', '/memories/5', { text: 'Mag Tee', version: 'v1' });
  expect(await screen.findByText('Mag Kakao')).toBeDefined();
  expect((await screen.findByRole('alert')).textContent).toMatch(refused);

  // The person has seen that, and decides for their own text.
  expect((screen.getByLabelText(field) as HTMLInputElement).value).toBe(' Mag Tee ');
  answer = () => null;
  fireEvent.click(button(save));
  await core.received('PATCH', '/memories/5', { text: 'Mag Tee', version: 'v2' });
  expect(await screen.findByText(done)).toBeDefined();
  expect(screen.queryByLabelText(field)).toBeNull();
  // The person's own words are not rewritten.
  expect(screen.queryByRole('button', { name: /^(Ändern|Change): Alex sagte/ })).toBeNull();
});

test.each([
  ['de', 'Ändern: Mag Kaffee ohne Zucker', 'Neuer Text', 'Geändert.'],
  ['en', 'Change: Mag Kaffee ohne Zucker', 'New text', 'Changed.'],
] as const)('saves a fact once however often it is sent (%s)', async (language, change, field, done) => {
  let changes = 0;
  const core = mockCore({
    ...household,
    '/memories': household['/memories'].map((memory) => ({ ...memory, version: 'v1' })),
    'PATCH /memories/5': () => (++changes > 1 ? refuse(409, 'Dieser Eintrag wurde inzwischen geändert.')() : null),
  });
  setLanguage(language);
  open('memories');
  fireEvent.click(await screen.findByRole('button', { name: change }));
  const input = screen.getByLabelText(field);
  fireEvent.change(input, { target: { value: 'Mag Tee' } });
  const form = input.closest('form') as HTMLFormElement;
  fireEvent.submit(form);
  fireEvent.submit(form);
  await core.received('PATCH', '/memories/5', { text: 'Mag Tee', version: 'v1' });
  expect(await screen.findByText(done)).toBeDefined();
  expect(changes).toBe(1);
  expect(screen.queryByRole('alert')).toBeNull();
});

test('names the reminder it is about to delete', async () => {
  const core = mockCore(household);
  open('reminders');
  await screen.findByText('Paket mitnehmen');
  fireEvent.click(button('Löschen: Paket mitnehmen'));
  expect(screen.getByRole('alertdialog').textContent).toContain('«Paket mitnehmen»');
  confirm('Löschen');
  await core.received('DELETE', '/reminders/9');
});

test.each([
  ['de', 'Gesprächszusammenfassung', 'Frühere Zusammenfassung, Pebbo nutzt sie nicht mehr'],
  ['en', 'Conversation summary', 'Earlier summary, no longer used by Pebbo'],
] as const)('tells summaries that Pebbo no longer uses apart in %s', async (language, used, unused) => {
  mockCore(household);
  setLanguage(language);
  open('memories');
  const entry = async (text: string) => (await screen.findByText(text)).closest('li')?.textContent;
  expect(await entry('Alex sagte: «Ich gehe ins Kino.»')).toContain(used);
  expect(await entry('Alex mag Zucker.')).toContain(unused);
  expect(await entry('Alex sagte: «Ich mag Tee.»')).toContain(unused);
});

test('words the time of a reminder like Pebbo in German and formats it in English', async () => {
  mockCore(household);
  const german = open('reminders');
  expect(await screen.findByText('Alex · morgen um 07:30')).toBeDefined();
  german.unmount();

  setLanguage('en');
  open('reminders');
  expect(await screen.findByText(/^Alex · Wednesday.* at 0?7:30/)).toBeDefined();
});

test('pairs, renames and removes a body', async () => {
  const core = mockCore(household);
  open('devices');

  expect(await screen.findByText('Wohnzimmer')).toBeDefined();
  expect(screen.getByText('Ein Gerät wartet gerade auf die Kopplung.')).toBeDefined();
  const code = screen.getByLabelText('Kopplungscode vom Bildschirm des Geräts') as HTMLInputElement;
  fireEvent.change(code, { target: { value: '12a3456789' } });
  expect(code.value).toBe('123456');
  fireEvent.click(button('Koppeln'));
  await core.received('POST', '/devices/pair', { code: '123456' });

  fireEvent.click(button('Umbenennen: Gerät mit dem Namen Wohnzimmer'));
  fireEvent.change(screen.getByLabelText('Neuer Name für dieses Gerät'), { target: { value: 'Stube' } });
  fireEvent.click(button('Speichern'));
  await core.received('PATCH', '/devices/3', { name: 'Stube' });

  clickAndConfirm('Entfernen: Gerät mit dem Namen Wohnzimmer');
  await core.received('DELETE', '/devices/3');
});

test('says which paired body a waiting one would replace', async () => {
  const [paired, waiting] = household['/devices'];
  mockCore({ ...household, '/devices': [paired, { ...waiting, replaces: 'Wohnzimmer' }, { ...waiting, id: -5, replaces: 'Wohnzimmer' }] });
  open('devices');
  const note = await screen.findByText(/meldet sich als dieser gekoppelte Körper: Wohnzimmer/);
  expect(note.textContent?.match(/Wohnzimmer/g)).toHaveLength(1);
  expect(note.getAttribute('role')).toBe('status');
  expect(note.textContent).not.toMatch(/fallen dabei weg/);
});

test('names the entries that go when a body was paired more than once', async () => {
  const [paired, waiting] = household['/devices'];
  mockCore({ ...household, '/devices': [paired, { ...waiting, replaces: 'Wohnzimmer', drops: ['Küche', 'Früher'] }] });
  open('devices');
  await screen.findByText(/Körper: Wohnzimmer\. .* der Name bleibt\. .* fallen dabei weg: Küche, Früher\./);
});

test('asks for the owner on first use and shows nothing else', async () => {
  const core = mockCore();
  open('calendar');
  expect(await screen.findByText('Willkommen bei Pebbo')).toBeDefined();
  expect(screen.queryByRole('navigation')).toBeNull();
  fireEvent.change(screen.getByLabelText('Dein Vorname'), { target: { value: 'Alex' } });
  fireEvent.click(button("Los geht's"));
  await core.received('POST', '/people', { name: 'Alex', role: 'owner' });
});

describe('navigation', () => {
  const sections = Object.values(SECTION_GROUPS).flat() as Section[];

  test.each(['de', 'en'] as const)('opens every section in %s without mixing languages', async (language) => {
    mockCore({ ...household, '/voice-claims': [] });
    setLanguage(language);
    const { rerender } = open();
    const { control } = MESSAGES[language];
    const navigation = await screen.findByRole('navigation', { name: control.title });
    for (const section of sections) {
      rerender(<ControlCenter section={section} pebbo={pebboWith()} />);
      const link = within(navigation).getByRole('link', { name: control.sections[section].label });
      expect(link.getAttribute('href')).toBe(addressOf(section));
      expect(link.getAttribute('aria-current')).toBe('page');
      const title = screen.getByRole('heading', { level: 1, name: control.sections[section].label });
      expect(document.activeElement).toBe(title);
      await waitFor(() => expect(screen.queryByText(MESSAGES[language].common.loading)).toBeNull());
      expect(screen.queryByRole('alert')).toBeNull();
    }
  });

  test('the menu of narrow windows opens, closes with Escape and returns the focus', async () => {
    mockCore(household);
    open();
    const menu = await screen.findByRole('button', { name: 'Bereiche' });
    expect(menu.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(menu);
    expect(menu.getAttribute('aria-expanded')).toBe('true');
    fireEvent.keyDown(screen.getByRole('link', { name: 'Kalender' }), { key: 'Escape' });
    expect(menu.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(menu);
  });

  /** The browser moves the focus after the key goes down. */
  const tabTo = (target: HTMLElement) => {
    fireEvent.keyDown(document.activeElement!, { key: 'Tab' });
    act(() => target.focus());
  };

  test('the menu closes when the Tab key leaves it in either direction, so it covers nothing', async () => {
    mockCore(household);
    open();
    const menu = await screen.findByRole('button', { name: 'Bereiche' });
    for (const target of [screen.getByLabelText('Vorname'), screen.getByRole('button', { name: 'Zum Inhalt' })]) {
      menu.focus();
      fireEvent.click(menu);
      tabTo(screen.getByRole('link', { name: 'Kalender' }));
      expect(menu.getAttribute('aria-expanded')).toBe('true');
      tabTo(target);
      expect(menu.getAttribute('aria-expanded')).toBe('false');
      expect(document.activeElement).toBe(target);
    }
  });

  // Closing it would move what is pressed away before the click. The layout check measures that.
  test('the menu stays open while a mouse or a finger presses something next to it', async () => {
    mockCore(household);
    open();
    const menu = await screen.findByRole('button', { name: 'Bereiche' });
    const field = screen.getByLabelText('Vorname');
    menu.focus();
    fireEvent.click(menu);
    // The Tab key was the last one, but it is not what moves the focus now.
    tabTo(screen.getByRole('link', { name: 'Kalender' }));
    fireEvent.pointerDown(field);
    act(() => field.focus());
    expect(menu.getAttribute('aria-expanded')).toBe('true');
    fireEvent.pointerUp(field);
    fireEvent.click(field);
    expect(menu.getAttribute('aria-expanded')).toBe('true');
    // From there, the Tab key moves on under the open menu.
    tabTo(screen.getByRole('heading', { level: 1 }));
    expect(menu.getAttribute('aria-expanded')).toBe('false');
  });

  test('every control has a name', async () => {
    mockCore(household);
    const { container, rerender } = open();
    await screen.findByText(/^Stimme bekannt · 3 Proben/);
    for (const section of sections) {
      rerender(<ControlCenter section={section} pebbo={pebboWith()} />);
      await waitFor(() => expect(screen.queryByText('Lädt …')).toBeNull());
      for (const role of ['button', 'textbox', 'combobox', 'switch', 'link', 'radio']) {
        expect(screen.queryAllByRole(role, { name: '' }), `${role} in ${section}`).toEqual([]);
      }
      for (const field of container.querySelectorAll('input, select')) {
        const named = field.hasAttribute('aria-label') || field.closest('label') !== null;
        expect(named, `${field.outerHTML} in ${section}`).toBe(true);
      }
    }
  });
});

describe('when something goes wrong', () => {
  test('says that it is loading, then that the core is unreachable, and recovers', async () => {
    const core = mockCore({ ...household, '/people': unreachable });
    open();
    expect(screen.getByText('Lädt …')).toBeDefined();
    expect((await screen.findByRole('alert')).textContent).toContain('Der Kern antwortet nicht. Läuft er noch?');
    expect(screen.getAllByText('Kern nicht erreichbar').length).toBeGreaterThan(0);

    core.answers['/people'] = household['/people'];
    press('Nochmal versuchen: Personen');
    expect(await screen.findByText(/^Stimme bekannt · 3 Proben/)).toBeDefined();
    expect(screen.queryByRole('alert')).toBeNull();
    // The button is gone, so reading starts at the title.
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('heading', { level: 1, name: 'Personen' })));
    expect(screen.getByText('Kern verbunden')).toBeDefined();
  });

  test('trying again without success leaves the keyboard focus on the button', async () => {
    mockCore({ '/people': unreachable });
    open();
    await screen.findByRole('alert');
    press('Nochmal versuchen: Personen');
    await waitFor(() => expect(button('Nochmal versuchen: Personen').getAttribute('aria-disabled')).toBe('false'));
    expect(document.activeElement).toBe(button('Nochmal versuchen: Personen'));
  });

  test('when the core comes back by itself, the focus moves on from the button that is gone', async () => {
    vi.useFakeTimers();
    const core = mockCore({ ...household, '/devices': unreachable });
    open('devices');
    const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
    await wait(10);
    press('Nochmal versuchen: Roboterkörper');
    await wait(10);
    // It failed again, and so does the next refresh.
    await wait(4100);
    expect(document.activeElement).toBe(button('Nochmal versuchen: Roboterkörper'));

    core.answers['/devices'] = household['/devices'];
    await wait(4100);
    expect(screen.queryByRole('button', { name: 'Nochmal versuchen: Roboterkörper' })).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('region', { name: 'Roboterkörper' }));
  });

  test.each(['a field someone is typing in', 'nothing'])('when the core comes back by itself, the focus stays on %s', async (where) => {
    vi.useFakeTimers();
    const core = mockCore({ ...household, '/phones': unreachable });
    open('devices');
    const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
    await wait(10);
    press('Nochmal versuchen: Handys');
    await wait(10);
    const field = screen.getByLabelText('Kopplungscode vom Bildschirm des Geräts') as HTMLInputElement;
    field.focus();
    fireEvent.change(field, { target: { value: '123' } });
    if (where === 'nothing') field.blur();
    const before = document.activeElement;
    const moved = vi.fn();
    document.addEventListener('focusin', moved);
    core.answers['/phones'] = household['/phones'];
    await wait(5100);
    document.removeEventListener('focusin', moved);
    expect(screen.getByText('Noch kein Handy gekoppelt.')).toBeDefined();
    expect(moved).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(before);
    expect(field.value).toBe('123');
  });

  test('typing goes on while an entry next to it disappears, and the focus moves on from an entry that is gone', async () => {
    vi.useFakeTimers();
    let devices = [household['/devices'][0]!, { ...household['/devices'][0]!, id: 5, name: 'Stube' }];
    mockCore({ ...household, '/devices': () => devices });
    open('devices');
    const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
    await wait(10);
    press('Umbenennen: Gerät mit dem Namen Stube');
    const field = screen.getByLabelText('Neuer Name für dieses Gerät') as HTMLInputElement;
    fireEvent.change(field, { target: { value: 'Stu' } });
    expect(document.activeElement).toBe(field);
    devices = devices.slice(1);
    await wait(4100);
    expect(screen.queryByText('Wohnzimmer')).toBeNull();
    expect(document.activeElement).toBe(field);
    expect(field.value).toBe('Stu');

    // Another window removed this one too.
    devices = [];
    await wait(4100);
    expect(field.isConnected).toBe(false);
    expect(document.activeElement).toBe(screen.getByRole('region', { name: 'Roboterkörper' }));
  });

  test('errors of different areas are shown together, each with its own way back', async () => {
    mockCore({
      ...household,
      '/phones': { phones: [{ id: 5, person_id: 1, name: 'Testhandy', created_at: 0, last_seen_at: null }], pairings: [], ended: [] },
      'DELETE /devices/3': refuse(500),
      'DELETE /phones/5': refuse(404),
    });
    open('devices');
    await screen.findByText('Testhandy');
    clickAndConfirm('Entfernen: Gerät mit dem Namen Wohnzimmer');
    await screen.findByRole('alert');
    clickAndConfirm('Entkoppeln: Testhandy');
    await waitFor(() => expect(screen.getAllByRole('alert')).toHaveLength(2));
    const [first, second] = screen.getAllByRole('alert');
    // Each says where it comes from.
    expect(first!.textContent).toBe('Roboterkörper: Im Kern ist etwas schiefgegangen. Versuch es nochmal.');
    expect(second!.textContent).toBe('Handys: Das gibt es hier nicht oder nicht mehr.');
    // One list, so the layout puts one below the other.
    expect(first!.parentElement).toBe(second!.parentElement);
    fireEvent.click(within(second!).getByRole('button', { name: 'Meldung schliessen: Handys' }));
    expect(screen.getAllByRole('alert')).toEqual([first]);
    press('Meldung schliessen: Roboterkörper');
    expect(screen.queryByRole('alert')).toBeNull();
    expect(document.activeElement).toBe(button('Entfernen: Gerät mit dem Namen Wohnzimmer'));
  });

  test.each([
    ['de', 'Nochmal versuchen', ['Roboterkörper', 'Handys']],
    ['en', 'Try again', ['Robot bodies', 'Phones']],
  ] as const)('areas that cannot be loaded are told apart in %s', async (language, retry, areas) => {
    mockCore({ ...household, '/devices': unreachable, '/phones': unreachable });
    setLanguage(language);
    open('devices');
    await waitFor(() => expect(screen.getAllByRole('alert')).toHaveLength(2));
    for (const [index, area] of areas.entries()) {
      const alert = screen.getAllByRole('alert')[index]!;
      expect(alert.textContent).toMatch(new RegExp(`^${area}: `));
      expect(within(alert).getByRole('button', { name: `${retry}: ${area}` })).toBeDefined();
    }
  });

  test('an error ends with its section, and one about people stays in every section', async () => {
    mockCore({ ...household, 'POST /people': refuse(500), 'DELETE /devices/3': refuse(500) });
    const { rerender } = open();
    fireEvent.change(await screen.findByLabelText('Vorname'), { target: { value: 'Mia' } });
    press('Einladen');
    await screen.findByRole('alert');
    rerender(<ControlCenter section="devices" pebbo={pebboWith()} />);
    await screen.findByText('Wohnzimmer');
    clickAndConfirm('Entfernen: Gerät mit dem Namen Wohnzimmer');
    await waitFor(() => expect(screen.getAllByRole('alert')).toHaveLength(2));
    rerender(<ControlCenter section="reminders" pebbo={pebboWith()} />);
    expect(screen.getAllByRole('alert').map((alert) => alert.textContent)).toEqual([
      'Personen: Im Kern ist etwas schiefgegangen. Versuch es nochmal.',
    ]);
  });

  test('explains missing access without calling the core unreachable', async () => {
    mockCore({ '/people': refuse(403) });
    setLanguage('en');
    open();
    expect((await screen.findByRole('alert')).textContent).toContain('The control centre only opens on the computer');
    expect(screen.getByText('Core connected')).toBeDefined();
  });

  test('keeps the last known state while the core is silent', async () => {
    vi.useFakeTimers();
    const core = mockCore(household);
    open();
    await act(() => vi.advanceTimersByTimeAsync(10));
    core.answers['/people'] = unreachable;
    await act(() => vi.advanceTimersByTimeAsync(4100));
    expect(screen.getByText(/Du siehst den letzten bekannten Stand/)).toBeDefined();
    expect(screen.getByText(/^Stimme bekannt · 3 Proben/)).toBeDefined();
    core.answers['/people'] = household['/people'];
    await act(() => vi.advanceTimersByTimeAsync(4100));
    expect(screen.queryByText(/Du siehst den letzten bekannten Stand/)).toBeNull();
  });

  test('says once that everything is outdated, and why', async () => {
    vi.useFakeTimers();
    const core = mockCore(household);
    open('devices');
    await act(() => vi.advanceTimersByTimeAsync(10));
    for (const url of ['/people', '/devices', '/phones']) core.answers[url] = refuse(500, 'Internal Server Error');
    await act(() => vi.advanceTimersByTimeAsync(4100));
    // The core answers, so it is not silent.
    expect(screen.getAllByText(/Du siehst den letzten bekannten Stand/).map((element) => element.textContent)).toEqual([
      'Das liess sich gerade nicht aktualisieren. Du siehst den letzten bekannten Stand.',
    ]);
    core.answers['/people'] = unreachable;
    await act(() => vi.advanceTimersByTimeAsync(4100));
    expect(screen.getByText(/^Der Kern antwortet gerade nicht\./)).toBeDefined();
  });

  test('an error of an action stays until it is read, and what was typed is not lost', async () => {
    vi.useFakeTimers();
    mockCore({ ...household, 'POST /people': refuse(409, 'Es gibt schon jemanden namens Sara.') });
    setLanguage('en');
    open();
    await act(() => vi.advanceTimersByTimeAsync(10));
    fireEvent.change(screen.getByLabelText('First name'), { target: { value: 'Sara' } });
    press('Invite');
    await act(() => vi.advanceTimersByTimeAsync(10));
    expect(screen.getByRole('alert').textContent).toBe('Profiles: There is already someone called Sara.');
    // The list is read again every few seconds. That must not wipe the error.
    await act(() => vi.advanceTimersByTimeAsync(9000));
    expect(screen.getByRole('alert')).toBeDefined();
    expect((screen.getByLabelText('First name') as HTMLInputElement).value).toBe('Sara');
    press('Close message: Profiles');
    expect(screen.queryByRole('alert')).toBeNull();
    // Back to where it can be corrected.
    expect(document.activeElement).toBe(button('Invite'));
  });

  test('closing an error goes back to the entry it was about, or to the title if that is gone', async () => {
    vi.useFakeTimers();
    const people = [...household['/people']];
    mockCore({ ...household, '/voice-claims': [], '/people': () => people, 'DELETE /people/2': refuse(500) });
    open();
    const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
    await wait(10);
    clickAndConfirm('Entfernen: Sara');
    await wait(10);
    press('Meldung schliessen: Personen');
    expect(document.activeElement).toBe(button('Entfernen: Sara'));

    clickAndConfirm('Entfernen: Sara');
    await wait(10);
    button('Meldung schliessen: Personen').focus();
    people.pop();
    await wait(4100);
    expect(screen.queryByText('Sara')).toBeNull();
    press('Meldung schliessen: Personen');
    expect(document.activeElement).toBe(screen.getByRole('heading', { level: 1, name: 'Personen' }));
  });

  test('an error takes away the notice of the action before it', async () => {
    const core = mockCore(household);
    open();
    fireEvent.change(await screen.findByLabelText('Vorname'), { target: { value: 'Mia' } });
    fireEvent.click(button('Einladen'));
    const notice = await screen.findByText('Eingeladen: Mia.');
    core.answers['POST /people'] = refuse(409, 'Es gibt schon jemanden namens Mia.');
    await waitFor(() => expect((screen.getByLabelText('Vorname') as HTMLInputElement).value).toBe(''));
    fireEvent.change(screen.getByLabelText('Vorname'), { target: { value: 'Mia' } });
    fireEvent.click(button('Einladen'));
    await screen.findByRole('alert');
    expect(notice.textContent).toBe('');
    expect(notice.getAttribute('data-visible')).toBe('false');
  });

  test('quotes a message of the core it cannot translate', async () => {
    mockCore({ ...household, 'POST /people': refuse(400, 'Etwas ganz Neues.') });
    setLanguage('en');
    open();
    fireEvent.change(await screen.findByLabelText('First name'), { target: { value: 'Mia' } });
    fireEvent.click(button('Invite'));
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText('Etwas ganz Neues.').lang).toBe('de');
  });

  test('keeps the keyboard focus close by when what had it is gone', async () => {
    const people = [...household['/people'], { id: 3, name: 'Noah', role: 'adult', voice_enabled: true, voice_samples: 0, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'phone' }];
    mockCore({
      ...household,
      '/voice-claims': [],
      '/people': () => people,
      'DELETE /people/2': () => void people.splice(1, 1),
      'DELETE /people/3': () => void people.splice(1, 1),
    });
    open();
    await screen.findByText('Noah');
    const focused = () => document.activeElement?.querySelector('.entry-title')?.textContent;
    clickAndConfirm('Entfernen: Sara');
    await waitFor(() => expect(screen.queryByText('Sara')).toBeNull());
    await waitFor(() => expect(focused()).toContain('Noah'));
    // The last of the list: back to the one before.
    clickAndConfirm('Entfernen: Noah');
    await waitFor(() => expect(screen.queryByText('Noah')).toBeNull());
    await waitFor(() => expect(focused()).toContain('Alex'));
  });

  test('names the entry that gets the focus without waking Pebbo, even if it is called like that', async () => {
    // A new body is called "Pebbo" until someone renames it.
    const body = { id: 4, name: 'Pebbo', board: 'esp-box-3', status: 'paired', online: true, last_seen_at: 0 };
    const devices = [household['/devices'][0]!, body];
    mockCore({ ...household, '/devices': () => devices, 'DELETE /devices/3': () => void devices.shift(), 'DELETE /devices/4': () => void devices.shift() });
    open('devices');
    await screen.findByText('Wohnzimmer');
    clickAndConfirm('Entfernen: Gerät mit dem Namen Wohnzimmer');
    await waitFor(() => expect(document.activeElement?.className).toBe('entry'));
    const entry = document.activeElement!;
    expect(entry.getAttribute('aria-label')).toBe('Weiter in der Liste mit: Pebbo Online');
    expect(wakesPebbo(entry.getAttribute('aria-label')!)).toBe(false);
    // Only for that moment, so it is read as usual afterwards.
    press('Umbenennen: Gerät mit dem Namen Pebbo');
    expect(entry.hasAttribute('aria-label')).toBe(false);

    // The last one is gone: on to the area it was in.
    fireEvent.click(button('Entfernen: Gerät mit dem Namen Pebbo'));
    expect(wakesPebbo(screen.getByRole('alertdialog').textContent!)).toBe(false);
    confirm('Entfernen');
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('region', { name: 'Roboterkörper' })));
  });

  test('gives the focus back when a question is answered with no or an action fails', async () => {
    mockCore({ ...household, 'DELETE /people/2': refuse(500) });
    open();
    await screen.findByText(/^Stimme bekannt · 3 Proben/);
    press('Entfernen: Sara');
    confirm('Abbrechen');
    expect(document.activeElement).toBe(button('Entfernen: Sara'));
    clickAndConfirm('Entfernen: Sara');
    expect((await screen.findByRole('alert')).textContent).toBe('Personen: Im Kern ist etwas schiefgegangen. Versuch es nochmal.');
    expect(document.activeElement).toBe(button('Entfernen: Sara'));
  });

  describe('when the entry behind an open question disappears', () => {
    const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
    const device = (id: number, name: string) => ({ ...household['/devices'][0]!, id, name });
    const focusedEntry = () => document.activeElement?.closest('.entry')?.querySelector('.entry-title')?.textContent;

    /** Asks whether to remove the second of four bodies, which `gone` then removes behind the question. */
    async function ask(gone: number[]) {
      vi.useFakeTimers();
      let devices = [device(1, 'Eins'), device(2, 'Zwei'), device(3, 'Drei'), device(4, 'Vier')];
      const core = mockCore({ ...household, '/devices': () => devices, 'DELETE /devices/2': refuse(404, 'Dieses Gerät gibt es nicht.') });
      open('devices');
      await wait(10);
      press('Entfernen: Gerät mit dem Namen Zwei');
      devices = devices.filter(({ id }) => !gone.includes(id));
      await wait(4100);
      expect(screen.queryByText('Zwei')).toBeNull();
      // The question stays open and keeps the focus until it is answered.
      expect(document.activeElement).toBe(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Abbrechen' }));
      return core;
    }

    test.each([
      ['the next one', [2], 'Drei'],
      ['the closest one that is left', [2, 3], 'Vier'],
      ['the one before', [2, 3, 4], 'Eins'],
    ])('the focus goes to %s', async (_, gone, expected) => {
      await ask(gone);
      confirm('Abbrechen');
      await wait(10);
      expect(focusedEntry()).toContain(expected);
      expect(document.activeElement?.getAttribute('aria-label')).toMatch(/^Weiter in der Liste mit: /);
    });

    test('the focus goes to the area if nothing is left, also with Escape', async () => {
      await ask([1, 2, 3, 4]);
      // The browser closes the dialog by itself.
      act(() => (screen.getByRole('alertdialog') as HTMLDialogElement).close());
      await wait(10);
      expect(document.activeElement).toBe(screen.getByRole('region', { name: 'Roboterkörper' }));
    });

    test('a later choice of focus stays, also through refreshes', async () => {
      await ask([2]);
      const dialog = screen.getByRole('alertdialog') as HTMLDialogElement;
      const field = screen.getByLabelText('Kopplungscode vom Bildschirm des Geräts');
      act(() => {
        dialog.close();
        // Before the page hears that the dialog is closed.
        field.focus();
      });
      await wait(10);
      expect(document.activeElement).toBe(field);
      await wait(4100);
      expect(document.activeElement).toBe(field);
    });

    test('a yes says that it is gone, and closing that error leads back to the list', async () => {
      const core = await ask([2]);
      confirm('Entfernen');
      await wait(10);
      expect(core.calls).toContainEqual({ url: '/devices/2', method: 'DELETE' });
      expect(screen.getByRole('alert').textContent).toBe('Roboterkörper: Dieses Gerät gibt es nicht.');
      expect(focusedEntry()).toContain('Drei');
      press('Meldung schliessen: Roboterkörper');
      expect(focusedEntry()).toContain('Drei');
    });
  });

  test('a second click does not send a form twice', async () => {
    const core = mockCore(household);
    open();
    fireEvent.change(await screen.findByLabelText('Vorname'), { target: { value: 'Mia' } });
    fireEvent.click(button('Einladen'));
    fireEvent.click(screen.getByRole('button', { name: /Einladen|Einen Moment/ }));
    await screen.findByText('Eingeladen: Mia.');
    expect(core.calls.filter((call) => call.method === 'POST')).toHaveLength(1);
  });
});
