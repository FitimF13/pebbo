/** Approvals in the control centre, against a synthetic core with made-up people and devices. */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { APPROVAL_STATUSES, type Approval } from '@pebbo/contracts';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { MESSAGES, setLanguage, translateFromCore, type Language } from '../i18n';
import { createFormat } from '../i18n/format';
import { button, mockCore, press, refuse, unreachable } from '../test/core';
import { joined, listen } from '../test/speech';
import { pebboWith } from '../test/voice';
import { wakesPebbo } from '../test/wake';
import { exact, visible } from './approvalState';
import { ControlCenter } from './ControlCenter';
import { SETTLE_MS } from './decisions';
import type { Section } from '../route';

const NOW = new Date(2026, 11, 24, 7, 30).getTime();
const seconds = NOW / 1000;
const LOCK = 'zuhause_HassTurnOff';

const door: Approval = {
  id: 9007199254740991,
  tool: LOCK,
  source: 'mcp:zuhause',
  arguments: { name: 'Haustür', force: 1 },
  targets: [{ name: 'Haustür', domain: 'lock', area: 'Flur', kind: '' }],
  policy: 'owner',
  reason: 'guarded device',
  origin: 'voice',
  actor: { id: 2, name: 'Jonas' },
  requester: { id: 2, name: 'Jonas' },
  approver: { id: 1, name: 'Sara' },
  status: 'pending',
  outcome: '',
  created_at: seconds - 60,
  expires_at: seconds + 240,
  decided_at: null,
  can_approve: true,
  can_deny: true,
};
const script: Approval = { ...door, id: 12, tool: 'zuhause_script_gute_nacht', targets: [], reason: 'unknown tool', expires_at: seconds + 280, created_at: seconds - 20 };
/** As the core answers once a request is closed. */
const closed = (request: Approval, status: Approval['status'], outcome = ''): Approval => ({
  ...request,
  status,
  outcome,
  arguments: request.arguments && {},
  decided_at: seconds,
  can_approve: false,
  can_deny: false,
});

const people = [{ id: 1, name: 'Sara', role: 'owner', voice_enabled: true, voice_samples: 3 }];
const wait = (ms = 10) => act(() => vi.advanceTimersByTimeAsync(ms));
const settle = () => wait(SETTLE_MS + 50);

/** A core with these requests. A decision about one of them is stored and answered like there. */
function coreWith(...given: Approval[]) {
  const state = { requests: given };
  const core = mockCore({ '/people': people, '/approvals': () => state.requests });
  const store = (next: Approval) => {
    state.requests = state.requests.map((request) => (request.id === next.id ? next : request));
    return next;
  };
  for (const request of given) {
    core.answers[`POST /approvals/${request.id}`] = ({ body }: { body?: unknown }) =>
      store((body as { approve: boolean }).approve ? closed(request, 'done', 'done') : closed(request, 'denied'));
  }
  return { ...core, state, store, sent: () => core.calls.filter(({ method }) => method !== 'GET') };
}

const page = (section: Section = 'approvals') => <ControlCenter section={section} pebbo={pebboWith()} />;
async function open(section?: Section, language: Language = 'de') {
  setLanguage(language);
  const view = render(page(section));
  await wait();
  return view;
}
const look = (request: Approval = door) => press(new RegExp(`^(Ansehen|View): ${request.tool},`));
const details = () => screen.getByRole('region', { name: /^(Einzelheiten der Anfrage|Details of the request)$/ });
const texts = MESSAGES.de.approvals;
const yes = () => screen.queryByRole('button', { name: /^(Ja, einmal ausführen|Yes, carry out once)$/ });
const no = () => screen.queryByRole('button', { name: /^(Nein, ablehnen|No, turn down)$/ });

beforeEach(() => void vi.useFakeTimers({ now: NOW }));

describe('the contract with the core', () => {
  const source = (path: string) => readFileSync(join(dirname(fileURLToPath(import.meta.url)), '../../../../core/src/pebbo', path), 'utf8');
  const api = source('approvals/api.py');
  const fields = (name: string) => {
    const body = new RegExp(`^class ${name}\\(BaseModel\\):\\n([\\s\\S]*?)\\n\\n\\n`, 'm').exec(api)![1]!;
    return [...body.matchAll(/^ {4}(\w+):/gm)].map(([, field]) => field);
  };

  test('has the same fields, states and addresses', () => {
    expect(fields('ApprovalOut')).toEqual(Object.keys(door).sort((a, b) => fields('ApprovalOut').indexOf(a) - fields('ApprovalOut').indexOf(b)));
    expect(fields('PersonRef')).toEqual(Object.keys(door.actor));
    expect(fields('TargetOut')).toEqual(Object.keys(door.targets[0]!));
    expect(fields('DecisionIn')).toEqual(['approve']);
    const status = /^Status = Literal\[(.*)\]$/m.exec(source('approvals/storage.py'))![1]!;
    expect([...status.matchAll(/"(\w+)"/g)].map(([, name]) => name)).toEqual([...APPROVAL_STATUSES]);
    expect(api).toContain('APIRouter(prefix="/api/control/approvals")');
    expect(api).toContain('@router.post("/{approval_id}")');
  });

  test('knows every refusal of the core in English', () => {
    const refusals = [.../_ERRORS = \{([\s\S]*?)\n\}/.exec(api)![1]!.matchAll(/\(\d+, "(.*)"\)/g)].map(([, text]) => text!);
    expect(refusals).toHaveLength(3);
    for (const text of refusals) expect(translateFromCore('en', text), text).toBeDefined();
  });

  test('has a text for every reason to hold a call', () => {
    const policy = source('approvals/policy.py');
    for (const reason of Object.keys(texts.reasons)) expect(policy).toContain(`"${reason}"`);
    for (const { approvals } of Object.values(MESSAGES)) expect(Object.keys(approvals.reasons)).toEqual(Object.keys(texts.reasons));
  });
});

test.each(['de', 'en'] as const)('shows in %s what is asked, by whom, for what and until when, and decides nothing by that', async (language) => {
  const core = coreWith({ ...door, requester: { id: 3, name: 'Mia' } });
  await open('approvals', language);
  const { approvals } = MESSAGES[language];
  // The list names neither people nor devices.
  expect(document.body.textContent).not.toMatch(/Jonas|Mia|Haustür/);
  expect(yes()).toBeNull();

  look();
  expect(document.activeElement).toBe(details());
  const shown = details().textContent;
  for (const part of ['Mia', 'Jonas', 'Sara', LOCK, 'Haustür', 'Flur', 'name: "Haustür"', 'force: 1']) expect(shown).toContain(part);
  for (const text of [approvals.origins.voice, approvals.reasons['guarded device'], approvals.lockHint, approvals.integration('zuhause'), approvals.once]) {
    expect(shown).toContain(text);
  }
  expect(shown).toContain(approvals.remaining(createFormat(language).time(door.expires_at), 4));
  await settle();
  press(approvals.close);
  await wait();
  expect(document.activeElement).toBe(button(new RegExp(`^${approvals.look}`)));
  expect(core.sent()).toEqual([]);
});

test('says that a detail is withheld, and tells that from a call without details', async () => {
  coreWith({ ...door, source: 'pebbo', tool: 'remember', targets: [], arguments: null, reason: 'rule' }, { ...script, arguments: {} });
  await open();
  look({ ...door, tool: 'remember' });
  expect(details().textContent).toContain(texts.hiddenArguments);
  expect(details().textContent).toContain(texts.ownTool);
  expect(details().textContent).not.toContain(texts.noArguments);
  look(script);
  expect(details().textContent).toContain(texts.noArguments);
  expect(details().textContent).toContain(texts.noTargets);
  expect(details().textContent).not.toContain(texts.hiddenArguments);
});

test('shows text of others as text, with everything that would be invisible', async () => {
  const markup = '<img src=x onerror=alert(1)>';
  coreWith({ ...door, arguments: { name: markup, note: 'a\u202Eb' }, reason: '<b>new</b>', targets: [{ ...door.targets[0]!, name: markup }] });
  await open();
  look();
  expect(details().querySelector('img, b')).toBeNull();
  expect(details().textContent).toContain(`name: "${markup}"`);
  expect(details().textContent).toContain('note: "a\\u{202e}b"');
  expect(details().textContent).toContain(texts.reasonOther('<b>new</b>'));
  expect(visible('Tür\u200B\n')).toBe('Tür\\u{200b}\\u{a}');
  expect([exact('1'), exact(1), exact(['a', null])]).toEqual(['"1"', '1', '["a",null]']);
});

test.each([
  ['de', true, 'done'],
  ['en', true, 'done'],
  ['de', false, 'denied'],
  ['en', false, 'denied'],
] as const)('sends one decision in %s (yes: %s) and says what came of it', async (language, approve, state) => {
  const core = coreWith(door);
  await open('approvals', language);
  const { approvals } = MESSAGES[language];
  look();
  await settle();
  const said = listen(language);
  press(approve ? approvals.approve : approvals.deny);
  await wait();
  expect(core.sent()).toEqual([{ url: `/approvals/${door.id}`, method: 'POST', body: { approve } }]);
  expect(details().textContent).toContain(approvals.results[state]);
  expect(details().textContent).toContain(approvals.clearedArguments);
  expect([yes(), no()]).toEqual([null, null]);
  expect(document.activeElement).toBe(details());
  expect(within(screen.getByRole('region', { name: approvals.recent })).getByText(approvals.states[state])).toBeDefined();
  expect(said).toContain(approvals.results[state]);
  expect(joined(said).filter(wakesPebbo)).toEqual([]);
});

test.each([
  [closed(door, 'done', 'done'), 'done'],
  [closed(door, 'failed', 'failed'), 'failed'],
  [closed(door, 'failed', 'interrupted'), 'unknown'],
  [closed(door, 'invalid'), 'invalid'],
] as const)('a yes is not a success by itself (%#: %s)', async (answer, state) => {
  const core = coreWith(door);
  core.answers[`POST /approvals/${door.id}`] = () => core.store(answer);
  await open();
  look();
  await settle();
  press(texts.approve);
  await wait();
  expect(details().textContent).toContain(texts.results[state]);
  expect(screen.getByText(texts.states[state])).toBeDefined();
});

test('tells every end state apart, and none of them can be decided', async () => {
  const ends = APPROVAL_STATUSES.filter((status) => status !== 'pending' && status !== 'executing');
  coreWith(...ends.map((status, index) => closed({ ...door, id: index + 1 }, status)), { ...closed(door, 'done'), id: 99, status: 'new' as Approval['status'] });
  await open();
  const list = within(screen.getByRole('region', { name: texts.recent }));
  for (const state of [...ends, 'other'] as const) expect(list.getByText(texts.states[state])).toBeDefined();
  expect(list.queryAllByRole('button')).toEqual([]);
  expect(screen.getByText(texts.emptyTitle)).toBeDefined();
});

test('a double click sends one decision, and none about the next request', async () => {
  const core = coreWith(door, script);
  await open();
  look();
  // What was clicked to get here must not go on to the yes that now stands there.
  fireEvent.click(yes()!);
  expect(core.sent()).toEqual([]);
  await settle();
  fireEvent.click(yes()!, { detail: 1 });
  fireEvent.click(yes()!, { detail: 2 });
  fireEvent.click(no()!, { detail: 1 });
  await wait();
  expect(core.sent().map(({ body }) => body)).toEqual([{ approve: true }]);
  // The other one is still closed, so nothing of it can be hit.
  expect([yes(), no()]).toEqual([null, null]);
  look(script);
  fireEvent.click(yes()!);
  await wait(SETTLE_MS - 100);
  fireEvent.click(yes()!);
  expect(core.sent()).toHaveLength(1);
  await wait(200);
  fireEvent.click(no()!);
  await wait();
  expect(core.sent().slice(1)).toEqual([{ url: '/approvals/12', method: 'POST', body: { approve: false } }]);
});

test('two decisions at the same time stay apart, whichever answer comes first', async () => {
  const core = coreWith(door, script);
  const answers: Record<number, () => void> = {};
  for (const request of [door, script]) {
    core.answers[`POST /approvals/${request.id}`] = () =>
      new Promise((done) => (answers[request.id] = () => done(core.store(closed(request, request === door ? 'done' : 'denied')))));
  }
  await open();
  look();
  await settle();
  press(texts.approve);
  await wait();
  expect(details().textContent).toContain(texts.sending);
  expect(yes()!.getAttribute('aria-disabled')).toBe('true');
  // A slow tool does not keep the other request from being decided before it expires.
  look(script);
  await settle();
  press(texts.deny);
  await wait();
  answers[script.id]!();
  await wait();
  expect(details().textContent).toContain(texts.results.denied);
  look();
  await settle();
  expect(details().textContent).toContain(texts.sending);
  fireEvent.click(yes()!);
  answers[door.id]!();
  await wait();
  expect(details().textContent).toContain(texts.results.done);
  expect(core.sent()).toHaveLength(2);
});

test('a list that was read before the decision does not open the request again', async () => {
  const core = coreWith(door);
  await open();
  look();
  await settle();
  // This refresh sees the open request, but its answer takes longer than the decision.
  let late = () => {};
  core.answers['/approvals'] = () => new Promise((done) => (late = () => done([door])));
  await wait(4000);
  press(texts.approve);
  await wait();
  const before = late;
  core.answers['/approvals'] = () => [door];
  before();
  await wait(4100);
  expect(details().textContent).toContain(texts.results.done);
  expect([yes(), no()]).toEqual([null, null]);
  expect(core.sent()).toHaveLength(1);
});

describe('without a clear answer', () => {
  test.each([
    ['no connection', unreachable],
    ['an error in the core', refuse(500)],
    ['a gateway without a core', refuse(504)],
    ['an answer that is no JSON', () => new Response('<html>')],
    ['an answer about another request', () => closed(script, 'done')],
    ['an answer that changes nothing', () => door],
  ])('(%s) nothing is claimed and nothing is sent again', async (_, answer) => {
    const core = coreWith(door);
    core.answers[`POST /approvals/${door.id}`] = answer;
    await open();
    look();
    await settle();
    press(texts.approve);
    await wait();
    expect(screen.getByRole('alert').textContent).toContain(texts.unclear);
    expect(details().textContent).toContain(texts.stillOpen);
    await wait(20_000);
    expect(core.sent()).toHaveLength(1);
    // Only a person decides again, here with the opposite.
    core.answers[`POST /approvals/${door.id}`] = () => core.store(closed(door, 'denied'));
    press(texts.deny);
    await wait();
    expect(core.sent().map(({ body }) => body)).toEqual([{ approve: true }, { approve: false }]);
    expect(details().textContent).toContain(texts.results.denied);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  test('the state of the core counts, also if the yes had arrived', async () => {
    const core = coreWith(door);
    core.answers[`POST /approvals/${door.id}`] = () => {
      core.store(closed(door, 'done', 'done'));
      return unreachable();
    };
    await open();
    look();
    await settle();
    press(texts.approve);
    await wait();
    expect(details().textContent).toContain(texts.results.done);
    expect([yes(), no()]).toEqual([null, null]);
  });

  test('nothing can be decided until the core answers again', async () => {
    const core = coreWith(door);
    await open();
    look();
    await settle();
    core.answers[`POST /approvals/${door.id}`] = unreachable;
    core.answers['/approvals'] = unreachable;
    press(texts.approve);
    await wait();
    expect(details().textContent).toContain(texts.outdated);
    fireEvent.click(yes()!);
    fireEvent.click(no()!);
    await wait(4100);
    expect(core.sent()).toHaveLength(1);
    core.answers['/approvals'] = () => [door];
    await wait(4100);
    expect(details().textContent).toContain(texts.stillOpen);
    expect(yes()!.getAttribute('aria-disabled')).toBe('false');
  });
});

test.each([
  ['de', 403, 'Diese Freigabe kannst du nicht erteilen.', 'Diese Freigabe kannst du nicht erteilen.'],
  ['en', 403, 'Diese Freigabe kannst du nicht erteilen.', 'You cannot give this approval.'],
  ['en', 404, 'Diese Freigabe gibt es nicht.', 'This approval does not exist.'],
  ['en', 409, 'Diese Freigabe ist nicht mehr offen.', 'This approval is no longer open.'],
] as const)('says in %s that the core refused (%i) and shows what holds now', async (language, status, detail, message) => {
  const core = coreWith(door);
  core.answers[`POST /approvals/${door.id}`] = () => {
    core.state.requests = status === 404 ? [] : [status === 403 ? { ...door, can_approve: false } : closed(door, 'expired')];
    return refuse(status, detail)();
  };
  await open('approvals', language);
  const { approvals } = MESSAGES[language];
  look();
  await settle();
  press(approvals.approve);
  await wait();
  expect(screen.getByRole('alert').textContent).toContain(message);
  expect(details().textContent).toContain(status === 403 ? approvals.denyOnly : status === 404 ? approvals.gone : approvals.results.expired);
  expect(details().textContent).not.toContain(approvals.stillOpen);
  expect(yes()).toBeNull();
  expect(document.activeElement).toBe(details());
});

describe('what may be decided comes from the core alone', () => {
  test('no button without the right, whatever the texts say', async () => {
    const core = coreWith({ ...door, can_approve: false }, { ...script, can_approve: false, can_deny: false });
    await open();
    look();
    expect(yes()).toBeNull();
    expect(details().textContent).toContain(texts.denyOnly);
    look(script);
    expect([yes(), no()]).toEqual([null, null]);
    expect(details().textContent).toContain(texts.noRight);
    // Nobody is told that these wait for them.
    expect(screen.queryByText(texts.waiting(2))).toBeNull();
    expect(core.sent()).toEqual([]);
  });

  test('a right that is gone takes the button away while someone looks at it', async () => {
    const core = coreWith(door);
    await open();
    look();
    await settle();
    yes()!.focus();
    core.state.requests = [{ ...door, can_approve: false }];
    await wait(4100);
    expect(yes()).toBeNull();
    expect(document.activeElement).toBe(details());
  });

  test('a decision elsewhere and the removal of the person show at once', async () => {
    const core = coreWith(door);
    await open();
    look();
    core.state.requests = [closed(door, 'revoked')];
    await wait(4100);
    expect(details().textContent).toContain(texts.results.revoked);
    core.state.requests = [];
    await wait(4100);
    expect(details().textContent).toContain(texts.gone);
    expect(details().textContent).not.toContain('Jonas');
  });

  test('the time runs out by itself, also without an answer of the core', async () => {
    const core = coreWith({ ...door, expires_at: seconds + 5 });
    await open();
    look();
    await settle();
    core.answers['/approvals'] = unreachable;
    await wait(5000);
    expect([yes(), no()]).toEqual([null, null]);
    core.answers['/approvals'] = () => [{ ...door, expires_at: seconds + 5 }];
    await wait(4100);
    expect(details().textContent).toContain(texts.timeUp);
    expect(core.sent()).toEqual([]);
  });
});

test('a new request does not move the ones that wait, and a click right after it does nothing', async () => {
  const core = coreWith(door);
  await open();
  look();
  await settle();
  // The core lists the newest first.
  core.state.requests = [script, door];
  await wait(3300);
  const tools = [...screen.getByRole('region', { name: texts.open }).querySelectorAll('.entry-title')].map((title) => title.textContent);
  expect(tools).toEqual([expect.stringContaining(door.tool), expect.stringContaining(script.tool)]);
  fireEvent.click(yes()!);
  await wait();
  expect(core.sent()).toEqual([]);
});

describe('in the other sections', () => {
  test.each(['de', 'en'] as const)('a new request is announced in %s without its content, and following it decides nothing', async (language) => {
    const core = coreWith();
    const view = await open('people', language);
    const { approvals, routines } = MESSAGES[language];
    const said = listen(language);
    core.state.requests = [door];
    await wait(4100);
    expect(said).toContain(approvals.waiting(1));
    core.state.requests = [script, door];
    await wait(4100);
    expect(said).toContain(approvals.waiting(2));
    // One left while another came: still two, and still said.
    const before = said.length;
    core.state.requests = [{ ...script, id: 13, created_at: seconds + 8 }, script];
    await wait(4100);
    expect(said.slice(before)).toEqual([approvals.waiting(2)]);
    expect(said.join(' ')).not.toMatch(/Jonas|Haustür|zuhause/);
    expect(document.body.textContent).not.toMatch(/Jonas|Haustür|zuhause/);
    expect(joined(said).filter(wakesPebbo)).toEqual([]);

    expect(screen.getByRole('link', { name: routines.toApprovals }).getAttribute('href')).toBe('#/control/approvals');
    view.rerender(page('approvals'));
    await settle();
    expect(screen.queryByRole('link', { name: routines.toApprovals })).toBeNull();
    view.rerender(page('people'));
    await wait();
    expect(core.sent()).toEqual([]);
  });

  test('says when nobody knows whether something waits', async () => {
    const core = coreWith(door);
    core.answers['/approvals'] = refuse(500);
    await open('people');
    expect(screen.getByText(texts.waitingUnknown)).toBeDefined();
    core.answers['/approvals'] = () => [door];
    await wait(4100);
    expect(screen.getByText(texts.waiting(1))).toBeDefined();
  });

  test('the result of a decision is not lost on the way to another section', async () => {
    const core = coreWith(door);
    let answer = () => {};
    core.answers[`POST /approvals/${door.id}`] = () => new Promise((done) => (answer = () => done(core.store(closed(door, 'done')))));
    const view = await open();
    look();
    await settle();
    press(texts.approve);
    await wait();
    view.rerender(page('people'));
    answer();
    await wait();
    expect(screen.getByText(texts.results.done)).toBeDefined();
    view.rerender(page('approvals'));
    await wait();
    expect(screen.getByText(texts.states.done)).toBeDefined();
  });
});

test('nothing of a request reaches the storage or the log of the browser', async () => {
  const store = vi.spyOn(Storage.prototype, 'setItem');
  const logs = (['log', 'info', 'warn', 'error', 'debug'] as const).map((name) => vi.spyOn(console, name));
  const core = coreWith(door);
  await open();
  store.mockClear();
  look();
  await settle();
  core.answers[`POST /approvals/${door.id}`] = unreachable;
  press(texts.approve);
  await wait();
  expect(store).not.toHaveBeenCalled();
  for (const log of logs) expect(log).not.toHaveBeenCalled();
  expect(window.location.href).not.toMatch(/Haust|Jonas|9007199254740991/);
});

describe('a held step of a routine', () => {
  const routine = {
    id: 4, version: 'v', person_id: 1, name: 'Abend', text: '', description: 'Abends', status: 'active', waiting_for_owner: false,
    needs_owner: true, cooldown_minutes: 15, daily_limit: 6, created_at: seconds - 1000, last_run_at: seconds - 60,
  };
  const run = (outcome: string) => ({
    id: 5, routine_id: 4, started_at: seconds - 60, trigger: 'Abend', conditions: [], actions: [{ text: 'Haustür aufschliessen', ok: false, outcome }],
    result: 'failed', dry_run: false,
  });
  const step: Approval = { ...door, origin: 'routine:4' };
  const { routines } = MESSAGES.de;

  async function log(outcome: string, ...requests: Approval[]) {
    const core = coreWith(...requests);
    core.answers['/routines'] = [routine];
    core.answers['/routine-runs'] = [run(outcome)];
    await open('routines');
    return core;
  }

  test.each([
    ['can be decided now', [step], routines.heldOpen],
    ['waits for someone else', [{ ...step, can_approve: false }], routines.heldOther],
    ['has expired', [{ ...step, expires_at: seconds - 1 }], routines.heldClosed],
    ['was turned down', [closed(step, 'denied')], routines.heldClosed],
    ['belonged to a deleted routine of that number', [{ ...step, created_at: routine.created_at - 1 }], routines.heldClosed],
    ['belongs to another routine', [{ ...step, origin: 'routine:41' }], routines.heldClosed],
  ])('says that it %s', async (_, requests, text) => {
    const core = await log('held', ...requests);
    press(`${routines.log}: Abend`);
    expect(screen.getByText(text, { exact: false })).toBeDefined();
    expect(screen.getAllByRole('link', { name: routines.toApprovals }).length).toBeGreaterThan(0);
    expect(core.sent()).toEqual([]);
  });

  test('says that it is not known without an answer, and nothing about other steps', async () => {
    const core = await log('held', step);
    core.answers['/approvals'] = refuse(500);
    await wait(4100);
    press(`${routines.log}: Abend`);
    expect(screen.getByText(routines.heldUnknown, { exact: false })).toBeDefined();
    core.answers['/routine-runs'] = [run('failed')];
    await wait(4100);
    expect(screen.queryByText(routines.heldUnknown, { exact: false })).toBeNull();
  });

  test('says in the request that the yes is not for the routine', async () => {
    coreWith(step);
    await open();
    look();
    expect(details().textContent).toContain(texts.origins.routine);
  });
});
