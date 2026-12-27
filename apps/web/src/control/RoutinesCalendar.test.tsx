import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { MESSAGES } from '../i18n';
import { SpokenLanguage } from '../spoken';
import { button, clickAndConfirm, confirm, mockCore, press, refuse, renderPanel } from '../test/core';
import type { Person } from './api';
import { Calendar } from './Calendar';
import { Routines } from './Routines';
import { Shell } from './shell';

const people: Person[] = [
  { id: 1, name: 'Alex', role: 'owner', voice_enabled: true, voice_samples: 3, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'control centre' },
  { id: 2, name: 'Mia', role: 'child', voice_enabled: true, voice_samples: 1, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'phone' },
];

/** The core's own words, see routines/api.py. */
const OUTDATED = 'Diese Ansicht der Routine ist nicht mehr aktuell. Lade die Seite neu, lies die Routine noch einmal und entscheide dann.';

/** The innermost element with exactly this text, also when a part of it has a mark of its own. */
const whole = (text: string) => (_: string, element: Element | null) =>
  element?.textContent === text && ![...element.children].some((child) => child.textContent === text);

/** The same for a text with others next to it. */
const around = (text: string) => (_: string, element: Element | null) =>
  !!element?.textContent.includes(text) && ![...element.children].some((child) => child.textContent.includes(text));

const routine = {
  person_id: 1,
  text: '',
  needs_owner: false,
  waiting_for_owner: false,
  cooldown_minutes: 15,
  daily_limit: 6,
  trigger: { type: 'time', at: '07:00', weekdays: [] as number[] },
  conditions: [] as object[],
  actions: [{ type: 'say', text: 'Guten Morgen' }] as object[],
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
    { event_id: 3, version: 'local', person_id: 1, source_id: null, title: 'Zahnarzt', start: 1795500000, end: null, all_day: false, recurring: false },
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

test.each(['de', 'en'] as const)('requires a new look at each device before approval in %s', async (language) => {
  const { common, routines: t } = MESSAGES[language];
  const old = { ...routine, id: 3, version: 'old', name: 'Abends', status: 'paused', needs_owner: true, needs_review: true, description: 'Um vier schliessen.' };
  const step = { text: 'Haustür abschliessen', tool: 'haus_HassTurnOn', targets: [{ name: 'Haustür', area: 'Flur', domain: 'lock', kind: '' }] };
  const review = 'POST /routines/3/preview';
  const core = mockCore({
    '/routines': [old],
    '/routine-runs': [],
    [review]: { preview: null, steps: [{ ...step, text: 'Garage öffnen', blocked: true, unchecked_selectors: ['floor'] }] },
    'POST /routines/3/status': refuse(409, OUTDATED),
  });
  renderPanel(<Routines people={people} />, language);
  await screen.findByText(t.reviewNeeded);
  const approve = common.actionOn(t.approveReview, old.name);
  expect(screen.queryByText(t.status.active)).toBeNull();
  expect(screen.queryByRole('button', { name: common.actionOn(t.resume, old.name) })).toBeNull();
  press(common.actionOn(t.review, old.name));
  await screen.findByText(t.recreate);
  expect(screen.getByText('Garage öffnen')).toBeDefined();
  expect(screen.getByText(/floor/).textContent).toMatch(language === 'de' ? /prüfen/ : /check/);
  expect(screen.queryByRole('button', { name: approve })).toBeNull();
  const cover = { text: 'Tor schliessen', tool: 'haus_HassCloseCover', targets: [], asks_each_time: true };
  core.answers[review] = { preview: 'first', steps: [step, cover] };
  press(common.actionOn(t.review, old.name));
  await screen.findByText(step.text);
  expect(screen.getByText(language === 'de' ? /fragt jedes Mal/ : /asks every time/)).toBeDefined();
  for (const value of ['Flur', 'lock', step.tool]) expect(document.body.textContent).toContain(value);
  await core.received('POST', '/routines/3/preview', { version: 'old' });
  core.answers[review] = { preview: 'second', steps: [{ ...step, targets: [{ ...step.targets[0], area: 'Garage' }] }] };
  await waitFor(() => expect(button(approve).disabled).toBe(false));
  press(approve);
  await core.received('POST', '/routines/3/status', { version: 'old', status: 'active', preview: 'first' });
  await screen.findByText(/Garage/);
  expect(core.calls.filter(({ url }) => url.endsWith('/status'))).toHaveLength(1);
  expect(screen.queryByText(/Flur/)).toBeNull();
});

test('shows an unavailable device list without claiming an older routine is paused', async () => {
  const old = { ...routine, id: 3, name: 'Abends', status: 'active', review_unavailable: true };
  mockCore({ '/routines': [old], '/routine-runs': [] });
  renderPanel(<Routines people={people} />);
  await screen.findByText(/noch nicht prüfbar/i);
  expect(screen.queryByText('Pausiert')).toBeNull();
  expect(screen.getByText(MESSAGES.de.routines.status.active)).toBeDefined();
  expect(button('Pausieren: Abends')).toBeDefined();
});

test('shows at the routine that a step is blocked, without calling it active or paused', async () => {
  const old = { ...routine, id: 3, name: 'Abends', status: 'active', blocked: ['Home Assistant'] };
  mockCore({ '/routines': [old], '/routine-runs': [] });
  renderPanel(<Routines people={people} />);
  await screen.findByText(MESSAGES.de.routines.blocked('Home Assistant'));
  expect(screen.getByText(MESSAGES.de.routines.status.blocked)).toBeDefined();
  expect(screen.queryByText(MESSAGES.de.routines.status.active)).toBeNull();
  expect(button('Pausieren: Abends')).toBeDefined();
});

test.each(['paused', 'draft'])('an unavailable overview does not prevent activating a %s routine', async (status) => {
  const waiting = status === 'draft';
  const old = { ...routine, id: 3, version: 'old', name: 'Abends', status, waiting_for_owner: waiting, review_unavailable: true };
  const core = mockCore({ '/routines': [old], '/routine-runs': [] });
  renderPanel(<Routines people={people} />);
  await screen.findByText(/noch nicht prüfbar/i);
  const { common, routines: t } = MESSAGES.de;
  press(common.actionOn(waiting ? t.approve : t.resume, old.name));
  await core.received('POST', '/routines/3/status', { version: 'old', status: 'active' });
});

test.each(['de', 'en'] as const)('letting a routine without a valid approval run again is an approval in %s', async (language) => {
  const { common, routines: t } = MESSAGES[language];
  const moved = { ...routine, id: 3, version: 'moved', name: 'Abends', status: 'paused', needs_owner: true, approval_missing: true };
  const core = mockCore({ '/routines': [moved, { ...moved, id: 4, name: 'Morgens', approval_missing: false }], '/routine-runs': [] });
  renderPanel(<Routines people={people} />, language);
  await screen.findByText(t.approvalMissing);
  expect(screen.queryByRole('button', { name: common.actionOn(t.resume, 'Abends') })).toBeNull();
  expect(button(common.actionOn(t.resume, 'Morgens'))).toBeDefined();
  press(common.actionOn(t.approveAgain, 'Abends'));
  await core.received('POST', '/routines/3/status', { version: 'moved', status: 'active', approve: true });
  await screen.findByText(t.approved('Abends'));
});

const resting = { ...routine, id: 3, version: 'old', name: 'Abends', status: 'paused', needs_owner: true };

test.each([
  ['resume', 'approveAgain', { ...resting, approval_missing: false }, { approval_missing: true }],
  ['approveAgain', 'approveAgain', { ...resting, approval_missing: true }, {}],
  ['approve', 'approve', { ...resting, status: 'draft', waiting_for_owner: true }, {}],
] as const)('a press that began on "%s" does not end on "%s" for another version', async (before, after, shown, change) => {
  const { common, routines: t } = MESSAGES.de;
  let listed: object = shown;
  const core = mockCore({
    '/routines': () => [listed],
    '/routine-runs': [],
    'POST /routines/3/test': { say: 'Nichts passiert.', run: { id: 1, routine_id: 3, started_at: 1, trigger: '', conditions: [], actions: [], result: 'done', dry_run: true } },
  });
  renderPanel(<Routines people={people} />);
  await screen.findByText('Abends');
  const pressed = button(common.actionOn(t[before], 'Abends'));

  // The address of the server changes elsewhere, and the list is read again while the button is held.
  fireEvent.mouseDown(pressed);
  listed = { ...shown, ...change, version: 'moved' };
  press(common.actionOn(t.test, 'Abends'));
  await waitFor(() => expect(pressed.isConnected).toBe(false));

  const approve = button(common.actionOn(t[after], 'Abends'));
  expect(approve.disabled).toBe(true);
  await waitFor(() => expect(approve.disabled).toBe(false));
  expect(core.calls.filter(({ url }) => url.endsWith('/status'))).toHaveLength(0);
});

test('keeps the pause action and the active status next to a review notice', async () => {
  const old = { ...routine, id: 3, version: 'old', name: 'Abends', status: 'active', needs_review: true };
  const core = mockCore({ '/routines': [old], '/routine-runs': [] });
  renderPanel(<Routines people={people} />);
  await screen.findByText(MESSAGES.de.routines.status.active);
  press('Pausieren: Abends');
  await core.received('POST', '/routines/3/status', { version: 'old', status: 'paused' });
});

test('lists routines, approves, pauses, tries and shows the run log', async () => {
  const core = mockCore(responses);
  renderPanel(<Routines people={people} />);

  expect(await screen.findByText('Jeden Tag um 07:00 sage ich «Guten Morgen».')).toBeDefined();
  expect(screen.getByText('Wartet auf Freigabe')).toBeDefined();
  expect(screen.getByText(/Mia · nur mit Freigabe des Besitzers/)).toBeDefined();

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

test('words that are still being said are neither done nor failed', async () => {
  const { common, routines: texts } = MESSAGES.de;
  const run = (responses['/routine-runs'] as object[])[0]!;
  const actions = [
    { text: 'sage ich «Hallo»', ok: false, outcome: 'saying' },
    { text: 'sage ich «Bis bald»', ok: false, outcome: 'not heard' },
  ];
  mockCore({ ...responses, '/routine-runs': [{ ...run, conditions: [], actions }] });
  renderPanel(<Routines people={people} />);
  await screen.findByText('Wartet auf Freigabe');
  press(common.actionOn(texts.log, 'Guten Morgen'));
  const [saying, unheard] = [...screen.getByRole('list', { name: texts.log }).querySelectorAll('.step')];
  expect(saying!.textContent).toBe(`${texts.action}: sage ich «Hallo» (${texts.outcomes.saying})`);
  expect(saying!.hasAttribute('data-ok')).toBe(false);
  expect(unheard!.textContent).toContain(`${texts.notOk}, ${texts.action}: sage ich «Bis bald»`);
  expect(unheard!.getAttribute('data-ok')).toBe('false');
});

test('explains how to distinguish the possible servers of an older routine', async () => {
  const run = (responses['/routine-runs'] as object[])[0]!;
  const text = 'Der Server ist nicht eindeutig. Verbinde die passenden Server erneut, um ihre Werkzeuge zu prüfen. Bleibt der Name mehrdeutig, gib den Servern unterschiedliche Namen.';
  mockCore({
    ...responses,
    '/routine-runs': [{ ...run, result: 'skipped', conditions: [{ text, ok: false }], actions: [] }],
  });
  renderPanel(<Routines people={people} />, 'en');
  const { common, routines } = MESSAGES.en;
  await screen.findByText(routines.status.waiting);
  fireEvent.click(button(common.actionOn(routines.log, 'Guten Morgen')));
  expect(screen.getByRole('list', { name: routines.log }).textContent).toContain(
    'Reconnect the matching servers to check their tools. If the name is still ambiguous, give the servers distinct names.',
  );
});

test.each([
  ['de', 'Diese Routine kann nur ein Besitzer freigeben, und es gibt keinen.', /gekoppelten Handy/],
  ['en', 'Only an owner can approve this routine, and there is none.', /paired phone/],
] as const)('says in %s what a missing approval means and where to give it', async (language, noOwner, phone) => {
  const { common, control, routines: texts } = MESSAGES[language];
  const run = (responses['/routine-runs'] as object[])[0]!;
  mockCore({
    ...responses,
    '/routine-runs': [
      { ...run, result: 'skipped', conditions: [{ text: 'der Besitzer die Routine freigegeben hat', ok: false }], actions: [] },
    ],
    'POST /routines/2/status': refuse(409, 'Diese Routine kann nur ein Besitzer freigeben, und es gibt keinen.'),
  });
  renderPanel(<Routines people={people} />, language);
  await screen.findByText(texts.status.waiting);
  // Both ways to approve, and how to renew an approval that no longer holds.
  const hint = screen.getByText(texts.hint);
  expect(hint.textContent).toMatch(phone);
  for (const action of [texts.approve, texts.pause, texts.approveAgain]) expect(hint.textContent).toMatch(new RegExp(`[«“]${action}[»”]`));

  fireEvent.click(button(common.actionOn(texts.log, 'Guten Morgen')));
  const log = screen.getByRole('list', { name: texts.log }).textContent;
  expect(log).toContain(texts.results.skipped);
  expect(log).toContain(`${texts.notOk}, ${texts.condition}: der Besitzer die Routine freigegeben hat`);

  press(common.actionOn(texts.approve, 'Alex kommt'));
  expect((await screen.findByRole('alert')).textContent).toBe(`${control.sections.routines.label}: ${noOwner}`);
});

test.each([
  [
    'de',
    [
      'schliesse ich die Haustür auf (beim Lauf zurückgehalten, braucht eine Freigabe)',
      'schalte ich das Licht im Flur ein (erledigt)',
      'spiele ich Radio (nicht ausgeführt, das Werkzeug hat sich gerade geändert)',
      'schalte ich die Kaffeemaschine ein (nicht ausgeführt, das Werkzeug gibt es gerade nicht)',
      'schalte ich die Stehlampe ein (gesendet, Wirkung unbekannt)',
      'schalte ich den Ventilator ein (nicht ausgeführt, die Geräteliste war nicht lesbar)',
    ],
    /überspringt Pebbo die ganze Routine, bis du sie hier mit «Pausieren» und dann «Freigeben und fortsetzen» neu freigibst\./,
    /nur ab, wenn allein Uhrzeit, Sonnenaufgang oder Sonnenuntergang die Routine startet\. Spielt Anwesenheit oder ein Gerät mit, braucht dieser Schritt jedes Mal eine eigene Freigabe, auch nach dem Fortsetzen\. Die anderen Schritte laufen trotzdem\./,
  ],
  [
    'en',
    [
      'schliesse ich die Haustür auf (held during the run, needs an approval)',
      'schalte ich das Licht im Flur ein (done)',
      'spiele ich Radio (not carried out, the tool has just changed)',
      'schalte ich die Kaffeemaschine ein (not carried out, the tool is not there at the moment)',
      'schalte ich die Stehlampe ein (sent, effect unknown)',
      'schalte ich den Ventilator ein (not carried out, the list of devices could not be read)',
    ],
    /Pebbo skips the whole routine until you approve it again here with “Pause” and then “Approve and resume”\./,
    /only if nothing but the time, sunrise or sunset starts the routine\. If presence or a device plays a part, that step needs an approval of its own every time, also after resuming\. The other steps run anyway\./,
  ],
] as const)('tells in %s a skipped routine from a single step that was held', async (language, steps, skipped, held) => {
  const { common, routines: texts } = MESSAGES[language];
  const run = (responses['/routine-runs'] as object[])[0]!;
  const actions = [
    { text: 'schliesse ich die Haustür auf', ok: false, outcome: 'held' },
    { text: 'schalte ich das Licht im Flur ein', ok: true, outcome: 'done' },
    { text: 'spiele ich Radio', ok: false, outcome: 'changed' },
    { text: 'schalte ich die Kaffeemaschine ein', ok: false, outcome: 'unknown' },
    { text: 'schalte ich die Stehlampe ein', ok: false, outcome: 'effect unknown' },
    { text: 'schalte ich den Ventilator ein', ok: false, outcome: 'no overview' },
  ];
  mockCore({ ...responses, '/routine-runs': [{ ...run, trigger: 'wenn Alex kommt', conditions: [], result: 'partial', actions }] });
  renderPanel(<Routines people={people} />, language);
  const hint = (await screen.findByText(texts.hint)).textContent;
  expect(hint).toMatch(skipped);
  expect(hint).toMatch(held);

  fireEvent.click(button(common.actionOn(texts.log, 'Guten Morgen')));
  const log = screen.getByRole('list', { name: texts.log }).textContent;
  expect(log).toContain(texts.results.partial);
  expect(log).not.toContain(texts.results.skipped);
  for (const step of steps) expect(log).toContain(step);
});

test('decides about the version that was shown and says when it is out of date', async () => {
  const [shown] = responses['/routines'] as object[];
  const replaced = { ...shown, version: 'evening-1', name: 'Guten Abend', created_at: 5, description: 'Jeden Tag um 20:00 sage ich «Guten Abend».' };
  let listed = shown;
  const outdated = refuse(409, OUTDATED);
  const core = mockCore({ ...responses, '/routines': () => [listed], 'DELETE /routines/1?version=morning-1': outdated });
  renderPanel(<Routines people={people} />, 'en');
  await screen.findByText(whole('Jeden Tag um 07:00 sage ich «Guten Morgen».'));

  // Another routine gets the number while the question about the first one is open.
  press('Delete: Guten Morgen');
  listed = replaced;
  confirm('Delete');

  expect(await screen.findByText('This view of the routine is out of date. Reload the page, read the routine again and then decide.')).toBeDefined();
  expect(await screen.findByText(whole('Jeden Tag um 20:00 sage ich «Guten Abend».'))).toBeDefined();
  expect(core.calls.filter((call) => call.method === 'DELETE').map((call) => call.url)).toEqual(['/routines/1?version=morning-1']);
  clickAndConfirm('Delete: Guten Abend');
  await core.received('DELETE', '/routines/1?version=evening-1');
});

const field = (name: string) => screen.getByLabelText(name, { exact: false }) as HTMLInputElement;
const type = (name: string, value: string) => fireEvent.change(field(name), { target: { value } });

test.each(['de', 'en'] as const)('changes name, time, days, gap and text in %s', async (language) => {
  const { common, routines: t } = MESSAGES[language];
  const [monday, saturday] = language === 'de' ? ['Montag', 'Samstag'] : ['Monday', 'Saturday'];
  const actions = [
    { type: 'tool', tool: 'light.turn_on', arguments: {} },
    { type: 'say', text: 'Guten Morgen' },
  ];
  const shown = { ...routine, id: 1, version: 'v1', name: 'Morgen', status: 'active', actions };
  const core = mockCore({ '/routines': [shown], 'PATCH /routines/1': shown });
  renderPanel(<Routines people={people} />, language);
  fireEvent.click(await screen.findByRole('button', { name: common.actionOn(t.edit, 'Morgen') }));
  expect(button(common.actionOn(common.cancel, 'Morgen')).getAttribute('aria-expanded')).toBe('true');
  expect(document.activeElement).toBe(field(common.name));
  // Nothing has been changed yet.
  expect(button(common.save).disabled).toBe(true);
  // Only the text can be changed, not the device.
  expect(screen.getAllByLabelText(t.stepText, { exact: false })).toHaveLength(1);

  type(common.name, ' Früh ');
  type(t.time, '06:30');
  fireEvent.click(screen.getByRole('checkbox', { name: monday }));
  fireEvent.click(screen.getByRole('checkbox', { name: saturday }));
  type(t.gap, '30');
  type(t.stepText, 'Aufstehen');
  fireEvent.click(button(common.save));

  await core.received('PATCH', '/routines/1', {
    version: 'v1',
    name: 'Früh',
    at: '06:30',
    weekdays: [1, 2, 3, 4, 6],
    cooldown_minutes: 30,
    texts: [{ step: 1, text: 'Aufstehen' }],
  });
  await waitFor(() => expect(screen.queryByRole('button', { name: common.save })).toBeNull());
  expect(screen.getByRole('status').textContent).toBe(t.changed('Morgen'));
});

test('sends only what was changed and nothing that is empty or impossible', async () => {
  const { common, routines: t } = MESSAGES.de;
  const core = mockCore(responses);
  renderPanel(<Routines people={people} />);
  fireEvent.click(await screen.findByRole('button', { name: common.actionOn(t.edit, 'Guten Morgen') }));
  const save = () => button(common.save).disabled;

  for (const [name, wrong, right] of [
    [common.name, ' ', 'Guten Morgen'],
    [t.time, '', '07:00'],
    [t.gap, '-1', '15'],
    [t.gap, '1.5', '15'],
    [t.gap, '10081', '15'],
    [t.gap, '', '15'],
    [t.stepText, ' ', 'Guten Morgen'],
  ] as const) {
    type(name, wrong);
    expect(save(), `${name}: "${wrong}"`).toBe(true);
    type(name, right);
  }
  const days = screen.getAllByRole('checkbox');
  expect(days).toHaveLength(7);
  days.forEach((day) => fireEvent.click(day));
  expect(save()).toBe(true);
  days.forEach((day) => fireEvent.click(day));
  type(t.gap, '0');
  fireEvent.click(button(common.save));
  await core.received('PATCH', '/routines/1', { version: 'morning-1', cooldown_minutes: 0 });
});

test('offers only what the routine has and says when a change needs a new approval', async () => {
  const { common, routines: t } = MESSAGES.de;
  const lock = { ...routine, id: 3, version: 'v1', status: 'active', needs_owner: true };
  const arrival = { ...lock, name: 'Ankunft', trigger: { type: 'arrive', who: 1 }, actions: [{ type: 'tool', tool: 'lock', arguments: {} }] };
  // The days of a sunset the day before cannot be told apart from those of the condition.
  const sunset = {
    ...routine,
    id: 4,
    version: 'v1',
    name: 'Abend',
    status: 'paused',
    trigger: { type: 'sunset', weekdays: [0], offset_minutes: 30 },
    conditions: [{ type: 'weekday', days: [0, 1] }],
  };
  const unconfirmed = { ...routine, id: 5, version: 'v1', name: 'Idee', status: 'draft' };
  mockCore({ '/routines': [arrival, sunset, unconfirmed], 'PATCH /routines/3': { ...arrival, status: 'draft', waiting_for_owner: true } });
  renderPanel(<Routines people={people} />);
  fireEvent.click(await screen.findByRole('button', { name: common.actionOn(t.edit, 'Ankunft') }));
  expect(screen.queryByLabelText(t.time, { exact: false })).toBeNull();
  expect(screen.queryByLabelText(t.stepText, { exact: false })).toBeNull();
  expect(screen.getByText(t.editNeedsApproval, { exact: false })).toBeDefined();
  fireEvent.click(screen.getByRole('checkbox', { name: 'Montag' }));
  fireEvent.click(button(common.save));
  await waitFor(() => expect(screen.getByRole('status').textContent).toBe(t.changedWaiting('Ankunft')));

  fireEvent.click(button(common.actionOn(t.edit, 'Abend')));
  expect(screen.queryAllByRole('checkbox')).toEqual([]);
  expect(screen.queryByText(t.editNeedsApproval, { exact: false })).toBeNull();
  expect(screen.queryByRole('button', { name: common.actionOn(t.edit, 'Idee') })).toBeNull();
});

test.each(['de', 'en'] as const)('never saves over a routine that was changed meanwhile, in %s', async (language) => {
  const { common, routines: t } = MESSAGES[language];
  const [first] = responses['/routines'] as { version: string; name: string }[];
  let listed = { ...first!, trigger: routine.trigger };
  const outdated = refuse(409, OUTDATED);
  const core = mockCore({ '/routines': () => [listed], 'PATCH /routines/1': outdated });
  renderPanel(<Routines people={people} />, language);
  fireEvent.click(await screen.findByRole('button', { name: common.actionOn(t.edit, 'Guten Morgen') }));
  type(t.time, '06:00');
  listed = { ...listed, version: 'morning-2', trigger: { ...routine.trigger, at: '08:00' } };
  fireEvent.click(button(common.save));
  await core.received('PATCH', '/routines/1', { version: 'morning-1', at: '06:00' });

  // What was typed stays readable, but cannot be saved over the other change.
  expect(await screen.findByText(t.changedMeanwhile)).toBeDefined();
  expect(field(t.time).value).toBe('06:00');
  expect(button(common.save).disabled).toBe(true);

  fireEvent.click(button(common.actionOn(t.loadCurrent, 'Guten Morgen')));
  expect(field(t.time).value).toBe('08:00');
  expect(screen.queryByText(t.changedMeanwhile)).toBeNull();
  type(t.time, '06:15');
  core.answers['PATCH /routines/1'] = listed;
  fireEvent.click(button(common.save));
  await core.received('PATCH', '/routines/1', { version: 'morning-2', at: '06:15' });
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
  expect((await screen.findByText(whole('Jeden Tag um 07:00 sage ich «Guten Morgen».'))).getAttribute('lang')).toBe('de');
  expect(screen.getByText('Waiting for approval')).toBeDefined();
  fireEvent.click(button('History: Guten Morgen'));
  const runs = screen.getByRole('list', { name: 'History' });
  expect(runs.textContent).toContain('Action: sage ich «Guten Morgen» (spoken)');
  expect(within(runs).getByText(whole('sage ich «Guten Morgen»')).lang).toBe('de');
});

/** The language a screen reader takes for this text: that of the nearest mark, otherwise that of the page. */
const markOf = (element: Element, page: string) => element.closest('[lang]')?.getAttribute('lang') ?? page;

const SAID = { de: 'Jeden Tag um 07:00 sage ich «Guten Morgen».', en: 'Every day at 07:00, I\'ll say «Guten Morgen».' };
const DID = { de: 'sage ich «Guten Morgen»', en: 'I\'ll say «Guten Morgen»' };
/** Steps of the log that did not work out. They take another way to the page than the others. */
const UNMET = { de: 'niemand mehr zu Hause ist', en: 'nobody is at home any more' };
const UNHEARD = { de: 'sage ich «Ciao»', en: 'I\'ll say «Ciao»' };

/** A core that speaks this language and wrote its log in it. */
function coreSpeaking(spoken: 'de' | 'en', change: object = {}) {
  const [run] = responses['/routine-runs'] as object[];
  return mockCore({
    '/routines': [{ ...routine, id: 1, version: 'v', name: 'Guten Morgen', status: 'active', description: SAID[spoken], ...change }],
    '/routine-runs': [{ ...run, trigger: '07:00', conditions: [{ text: UNMET[spoken], ok: false }], actions: [{ text: DID[spoken], ok: true, outcome: 'spoken' }, { text: UNHEARD[spoken], ok: false, outcome: 'not heard' }] }],
    'POST /routines/1/test': { say: `(${DID[spoken]})`, run: {} },
  });
}

describe.each([
  ['de', 'de'],
  ['de', 'en'],
  ['en', 'de'],
  ['en', 'en'],
] as const)('a core that speaks %s with a page in %s', (spoken, page) => {
  test('says when routines are in another language and marks them with it', async () => {
    const { common, routines: t } = MESSAGES[page];
    coreSpeaking(spoken);
    renderPanel(<Routines people={people} />, page, spoken);
    expect(markOf(await screen.findByText(whole(SAID[spoken])), page)).toBe(spoken);
    expect(screen.queryByText(t.otherLanguage) !== null).toBe(spoken !== page);
    press(common.actionOn(t.test, 'Guten Morgen'));
    expect(markOf(await screen.findByText(whole(`(${DID[spoken]})`)), page)).toBe(spoken);

    // The log can be older than the choice of English, so its language is not known there.
    fireEvent.click(button(common.actionOn(t.log, 'Guten Morgen')));
    const log = within(screen.getByRole('list', { name: t.log }));
    for (const step of [UNMET, DID, UNHEARD]) {
      expect(markOf(log.getByText(around(step[spoken])), page)).toBe(spoken === 'de' ? 'de' : '');
    }
  });
});

test.each(['de', 'en'] as const)('names and marks no language of the core while it is not known, in %s', async (page) => {
  coreSpeaking('en');
  renderPanel(<Routines people={people} />, page, null);
  expect(markOf(await screen.findByText(whole(SAID.en)), page)).toBe('');
  const { common, routines: t } = MESSAGES[page];
  expect(screen.queryByText(t.otherLanguage)).toBeNull();
  fireEvent.click(button(common.actionOn(t.log, 'Guten Morgen')));
  const log = within(screen.getByRole('list', { name: t.log }));
  for (const step of [UNMET, DID, UNHEARD]) expect(markOf(log.getByText(around(step.en)), page)).toBe('');
});

test.each([
  ['de', 'en'],
  ['en', 'de'],
] as const)('no mark covers what someone dictated, with a core in %s and a page in %s', async (spoken, page) => {
  // Two dictated texts, one of them with such quotation marks of its own.
  const description = SAID[spoken].replace('«Guten Morgen»', '«Lies «Momo» vor» + «Buonanotte»');
  coreSpeaking(spoken, { description });
  renderPanel(<Routines people={people} />, page, spoken);
  const text = await screen.findByText(whole(description));
  expect(text.getAttribute('lang')).toBe(spoken);
  expect(text.querySelector('[lang=""]')?.textContent).toBe('Lies «Momo» vor» + «Buonanotte');
});

test.each([
  ['a step taught in German', { type: 'tool', spoken: 'Licht im Flur einschalten' }, ''],
  ['a step with English words', { type: 'tool', spoken: 'Licht im Flur einschalten', spoken_en: 'turn on Licht im Flur' }, 'en'],
])('an English core reads back %s, and the mark claims no more than is known', async (_, step, mark) => {
  const description = 'Every day at 07:00, I\'ll do that.';
  const core = coreSpeaking('en', { description, actions: [step], needs_review: true });
  core.answers['POST /routines/1/preview'] = { preview: null, steps: [{ text: 'I\'ll do that', tool: 'x', targets: [] }] };
  renderPanel(<Routines people={people} />, 'de', 'en');
  expect(markOf(await screen.findByText(description), 'de')).toBe(mark);
  press(MESSAGES.de.common.actionOn(MESSAGES.de.routines.review, 'Guten Morgen'));
  expect(markOf(await screen.findByText('I\'ll do that'), 'de')).toBe(mark);
});

test('an answer and a preview keep their language when the core restarts in another one', async () => {
  const core = coreSpeaking('de', { needs_review: true });
  core.answers['POST /routines/1/preview'] = { preview: null, steps: [{ text: 'mache ich das', tool: 'x', targets: [] }] };
  const page = renderPanel(<Routines people={people} />, 'en', 'de');
  const { common, routines: t } = MESSAGES.en;
  await screen.findByText(whole(SAID.de));
  press(common.actionOn(t.test, 'Guten Morgen'));
  await screen.findByText(whole(`(${DID.de})`));
  press(common.actionOn(t.review, 'Guten Morgen'));
  await screen.findByText('mache ich das');

  page.rerender(
    <SpokenLanguage value="en">
      <Shell>
        <Routines people={people} />
      </Shell>
    </SpokenLanguage>,
  );
  expect(screen.queryByText(t.otherLanguage)).toBeNull();
  expect(markOf(screen.getByText(whole(`(${DID.de})`)), 'en')).toBe('de');
  expect(markOf(screen.getByText('mache ich das'), 'en')).toBe('de');
});

test.each([
  ['de', 'jeden Tag', 'am Montag und Samstag'],
  ['en', 'every day', 'on Monday and Saturday'],
] as const)('says in %s on which days each kind of routine runs', async (language, everyDay, someDays) => {
  const days = { type: 'weekday', days: [0, 5] };
  const kinds: [string, object, object[], string | undefined][] = [
    ['A', { type: 'arrive', who: 1 }, [{ type: 'nobody_home' }], everyDay],
    ['B', { type: 'leave', who: 1 }, [days], someDays],
    ['C', { type: 'device', entity: 'sensor.door' }, [], everyDay],
    ['D', { type: 'time', at: '07:00', weekdays: [0, 5] }, [], someDays],
    ['E', { type: 'sunset', offset_minutes: 0, weekdays: [0, 2, 5] }, [days], someDays],
    // The start can fall on the day after the sunset, so the two selections cannot be combined here.
    ['F', { type: 'sunset', offset_minutes: 240, weekdays: [0] }, [{ type: 'weekday', days: [1] }], undefined],
  ];
  const routines = kinds.map(([name, trigger, conditions], id) => ({ ...routine, id, version: name, name, status: 'active', description: name, trigger, conditions }));
  mockCore({ ...responses, '/routines': routines });
  const { container } = renderPanel(<Routines people={people} />, language);
  await waitFor(() => expect(container.querySelectorAll('.entry-meta')).toHaveLength(kinds.length));
  const shown = [...container.querySelectorAll('.entry-meta')].map((line) => line.textContent?.split(' · ')[1]);
  expect(shown).toEqual(kinds.map(([, , , text]) => text));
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

test('selects a day outside the default agenda and removes only the chosen appointment', async () => {
  const event = { person_id: 1, source_id: null, title: 'Training', start: 1802509200, end: null, all_day: false, recurring: false };
  const core = mockCore({
    ...responses,
    '/calendar/events?day=2027-02-13': [{ ...event, event_id: 6, version: 'first' }, { ...event, event_id: 7, version: 'second' }],
  });
  renderPanel(<Calendar people={people} />);
  await screen.findByText('Zahnarzt');
  fireEvent.change(screen.getByLabelText('Tag anzeigen'), { target: { value: '2027-02-13' } });
  const buttons = await screen.findAllByRole('button', { name: 'Löschen: Training' });
  expect(buttons).toHaveLength(2);
  expect(screen.queryByText('Zahnarzt')).toBeNull();
  fireEvent.click(buttons[1]!);
  confirm('Löschen');
  await core.received('DELETE', '/calendar/events/7?version=second');
  expect(core.calls.filter((call) => call.method === 'DELETE')).toHaveLength(1);
  fireEvent.change(screen.getByLabelText('Tag anzeigen'), { target: { value: '' } });
  expect(await screen.findByText('Zahnarzt')).toBeDefined();
});

test('asks explicitly before removing an entire local series', async () => {
  const series = { event_id: 9, version: 'weekly', person_id: 1, source_id: null, title: 'Training', start: 1802509200, end: null, all_day: false, recurring: true };
  const core = mockCore({ '/calendar/events?days=14': [series] });
  renderPanel(<Calendar people={people} />);
  await screen.findByText('Training');
  press('Löschen: Training');
  expect(screen.getByRole('alertdialog').textContent).toContain('ganze Serie');
  confirm('Löschen');
  await core.received('DELETE', '/calendar/events/9?version=weekly&entire_series=true');
});

test.each([
  ['de', 'Kalender: Dieser Termin hat sich geändert. Bitte prüfe ihn noch einmal.'],
  ['en', 'Calendar: This appointment has changed. Please check it again.'],
] as const)('offers in %s a way to a day beyond the agenda and explains a refused deletion', async (language, said) => {
  const { calendar, common } = MESSAGES[language];
  const event = { event_id: 6, version: 'old', person_id: 1, source_id: null, title: 'Training', start: 1802509200, end: null, all_day: false, recurring: false };
  const core = mockCore({ '/calendar/events?days=14': [], '/calendar/events?day=2027-02-13': [event], '/calendar/events?day=2027-02-14': [] });
  core.answers['DELETE /calendar/events/6?version=old'] = refuse(409, 'Dieser Termin hat sich geändert. Bitte prüfe ihn noch einmal.');
  renderPanel(<Calendar people={people} />, language);
  expect(await screen.findByText(calendar.empty)).toBeDefined();
  const day = screen.getByLabelText(calendar.showDay);
  fireEvent.change(day, { target: { value: '2027-02-14' } });
  expect(await screen.findByText(calendar.emptyDay)).toBeDefined();
  fireEvent.change(day, { target: { value: '2027-02-13' } });
  fireEvent.click(await screen.findByRole('button', { name: `${common.delete}: Training` }));
  expect(screen.getByRole('alertdialog').textContent).toContain(calendar.deleteQuestion('Training'));
  confirm(common.delete);
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toBe(said);
  // Translated, so nothing is quoted in German.
  expect(alert.querySelector('[lang]')).toBeNull();
});

test.each(['de', 'en'] as const)('explains in %s that a whole series needs a confirmation', async (language) => {
  const { common } = MESSAGES[language];
  const event = { event_id: 6, version: 'old', person_id: 1, source_id: null, title: 'Training', start: 1802509200, end: null, all_day: false, recurring: false };
  const core = mockCore({ '/calendar/events?days=14': [event] });
  // The appointment became a series after this page had shown it.
  core.answers['DELETE /calendar/events/6?version=old'] = refuse(400, 'Bitte bestätige das Löschen der ganzen Serie.');
  renderPanel(<Calendar people={people} />, language);
  fireEvent.click(await screen.findByRole('button', { name: `${common.delete}: Training` }));
  confirm(common.delete);
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toBe(
    { de: 'Kalender: Bitte bestätige das Löschen der ganzen Serie.', en: 'Calendar: Please confirm that the whole series is to be deleted.' }[language],
  );
  expect(alert.querySelector('[lang]')).toBeNull();
});

test('a day the core refuses shows no appointments of another day', async () => {
  const core = mockCore(responses);
  core.answers['/calendar/events?day=0001-01-01'] = refuse(400, 'Dieses Datum kann ich nicht anzeigen.');
  renderPanel(<Calendar people={people} />);
  await screen.findByText('Zahnarzt');
  fireEvent.change(screen.getByLabelText('Tag anzeigen'), { target: { value: '0001-01-01' } });
  expect(await screen.findByText(new RegExp(MESSAGES.de.common.notRefreshed))).toBeDefined();
  expect(screen.queryByText('Zahnarzt')).toBeNull();
  // The way back stays.
  fireEvent.change(screen.getByLabelText('Tag anzeigen'), { target: { value: '' } });
  expect(await screen.findByText('Zahnarzt')).toBeDefined();
});

describe('the agenda in a browser outside the household time zone', () => {
  const at = (moment: string) => Date.parse(moment) / 1000;
  let id = 0;
  const appointment = (title: string, start: string, more: object = {}) => ({
    event_id: ++id,
    person_id: 1,
    source_id: null,
    title,
    start: at(start),
    end: null,
    all_day: false,
    recurring: false,
    start_offset: null,
    ...more,
  });
  const subscribed = { person_id: null, source_id: 8 };

  /** What the agenda shows, day by day: the heading and then each time with its title and details. */
  const agenda = () =>
    screen
      .getAllByRole('region', { name: /^(Termine|Appointments): / })
      .map((day) => [
        within(day).getByRole('heading').textContent,
        ...within(day)
          .getAllByRole('listitem')
          .map((entry) => [...entry.querySelectorAll('.when, .entry-title, .entry-meta')].map((part) => part.textContent!.trim()).join(' | ')),
      ]);

  /** Shows these appointments of a household in one zone to a browser in another one. */
  async function show(browser: string, household: string, events: { title: string }[], language: 'de' | 'en' = 'de') {
    vi.stubEnv('TZ', browser);
    expect(new Intl.DateTimeFormat().resolvedOptions().timeZone).toBe(browser);
    const core = mockCore({ '/calendar/zone': { time_zone: household }, '/calendar/events?days=14': events });
    renderPanel(<Calendar people={people} />, language);
    await screen.findByRole('form', { name: MESSAGES[language].calendar.addTitle });
    return core;
  }

  afterEach(() => {
    vi.unstubAllEnvs();
  });

  test('own and subscribed appointments share the household time and day', async () => {
    await show('Pacific/Honolulu', 'Europe/Zurich', [
      appointment('Ausflug', '2027-11-10T00:00:00+01:00', { all_day: true }),
      appointment('Ferien', '2027-11-10T00:00:00+01:00', { all_day: true, ...subscribed }),
      appointment('Zahnarzt', '2027-11-10T10:00:00+01:00'),
      appointment('Schulfest', '2027-11-10T10:00:00+01:00', subscribed),
      appointment('Nachtzug', '2027-11-11T00:15:00+01:00', subscribed),
    ]);
    expect(agenda()).toEqual([
      [
        'Mittwoch, 10. November',
        'Ganztägig | Ausflug | Alex',
        'Ganztägig | Ferien | Haushalt · abonniert',
        '10:00 | Zahnarzt | Alex',
        '10:00 | Schulfest | Haushalt · abonniert',
      ],
      ['Donnerstag, 11. November', '00:15 | Nachtzug | Haushalt · abonniert'],
    ]);
  });

  test('a late whole day does not come before earlier appointments', async () => {
    // The core sends whole days first.
    await show('UTC', 'Europe/Zurich', [
      appointment('Ferien', '2027-11-10T00:00:00+01:00', { all_day: true, ...subscribed }),
      appointment('Ausflug', '2027-11-12T00:00:00+01:00', { all_day: true }),
      appointment('Zahnarzt', '2027-11-04T09:00:00+01:00'),
      appointment('Kurs', '2027-11-10T00:30:00+01:00'),
      appointment('Coiffeur', '2027-11-11T09:00:00+01:00'),
    ]);
    expect(agenda()).toEqual([
      ['Donnerstag, 4. November', '09:00 | Zahnarzt | Alex'],
      ['Mittwoch, 10. November', 'Ganztägig | Ferien | Haushalt · abonniert', '00:30 | Kurs | Alex'],
      ['Donnerstag, 11. November', '09:00 | Coiffeur | Alex'],
      ['Freitag, 12. November', 'Ganztägig | Ausflug | Alex'],
    ]);
  });

  test.each([
    ['Europe/Zurich', '2027-10-31', '02:30', '+02:00', '+01:00', 'Sonntag, 31. Oktober'],
    ['Australia/Lord_Howe', '2027-04-04', '01:45', '+11:00', '+10:30', 'Sonntag, 4. April'],
  ])('both occurrences of a repeated time in %s stay apart and in order', async (zone, day, time, first, second, title) => {
    await show('America/New_York', zone, [
      appointment('Kurs', `${day}T${time}:00${first}`, { start_offset: first }),
      appointment('Schulfest', `${day}T${time}:00${second}`, { start_offset: second, ...subscribed }),
      appointment('Brunch', `${day}T10:00:00${second}`),
    ]);
    expect(agenda()).toEqual([
      [title, `${time} | Kurs | Alex · UTC${first}`, `${time} | Schulfest | Haushalt · UTC${second} · abonniert`, '10:00 | Brunch | Alex'],
    ]);
  });

  test.each([
    ['de', 'Pacific/Kiritimati', '2027-11-03T12:00:00Z', '2027-11-03'],
    ['en', 'America/New_York', '2027-11-03T23:30:00Z', '2027-11-04'],
  ] as const)('suggests in %s the household day and names its zone, also without appointments', async (language, browser, now, day) => {
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse(now));
    const core = await show(browser, 'Europe/Zurich', [], language);
    const { calendar } = MESSAGES[language];
    expect((screen.getByLabelText(calendar.date) as HTMLInputElement).value).toBe(day);
    expect(screen.getByText(calendar.zone('Europe/Zurich'))).toBeDefined();
    fireEvent.change(screen.getByLabelText(calendar.what), { target: { value: 'Coiffeur' } });
    fireEvent.click(button(calendar.submit));
    await core.received('POST', '/calendar/events', { person_id: 1, title: 'Coiffeur', start: day });
  });

  test('says nothing about the zone when browser and household share it', async () => {
    await show('Europe/Zurich', 'Europe/Zurich', []);
    expect(screen.queryByText(MESSAGES.de.calendar.zone('Europe/Zurich'))).toBeNull();
  });

  test.each([
    ['de', 'Kalender: Diese Uhrzeit gibt es an diesem Tag zweimal. Bitte wähle eine andere.'],
    ['en', 'Calendar: This time occurs twice on that day. Please choose another one.'],
  ] as const)('explains a repeated time in %s with something the form can do', async (language, said) => {
    const core = await show('UTC', 'Europe/Zurich', [], language);
    core.answers['POST /calendar/events'] = refuse(
      400,
      'Diese Uhrzeit gibt es zweimal. Bitte gib den UTC-Versatz an oder wähle eine andere.',
    );
    const { calendar } = MESSAGES[language];
    fireEvent.change(screen.getByLabelText(calendar.what), { target: { value: 'Coiffeur' } });
    fireEvent.click(button(calendar.submit));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe(said);
    // Translated, so nothing is quoted in German.
    expect(alert.querySelector('[lang]')).toBeNull();
  });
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
  await core.received('DELETE', '/calendar/events/3?version=local');
});
