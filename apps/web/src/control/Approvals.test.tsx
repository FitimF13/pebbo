/** Approvals in the control centre, against a synthetic core with made-up people and devices. */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { AppApproval, ApprovalStatus } from '@pebbo/contracts';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { MESSAGES, setLanguage, translateFromCore, type Language } from '../i18n';
import { createFormat } from '../i18n/format';
import { button, mockCore, press, refuse, unreachable } from '../test/core';
import { joined, listen } from '../test/speech';
import { pebboWith } from '../test/voice';
import { wakesPebbo } from '../test/wake';
import { exact, isRounded, resultOf, visible } from './approvalState';
import { ControlCenter } from './ControlCenter';
import { SETTLE_MS } from './decisions';
import type { Section } from '../route';

// Every status of the shared type: leaving one out or adding one does not compile.
const APPROVAL_STATUSES = Object.keys({
  pending: true,
  executing: true,
  done: true,
  failed: true,
  denied: true,
  revoked: true,
  expired: true,
  invalid: true,
} satisfies Record<ApprovalStatus, true>) as ApprovalStatus[];
const NOW = new Date(2026, 11, 24, 7, 30).getTime();
const seconds = NOW / 1000;
const LOCK = 'zuhause_HassTurnOff';

const door: AppApproval = {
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
  dispatch: null,
  outcome: '',
  created_at: seconds - 60,
  expires_at: seconds + 240,
  decided_at: null,
  can_approve: true,
  can_deny: true,
};
const script: AppApproval = { ...door, id: 12, tool: 'zuhause_script_gute_nacht', targets: [], reason: 'unknown tool', expires_at: seconds + 280, created_at: seconds - 20 };
/** As the core answers once a request is closed. */
const closed = (request: AppApproval, status: AppApproval['status'], outcome = ''): AppApproval => ({
  ...request,
  status,
  outcome,
  arguments: request.arguments && {},
  decided_at: seconds,
  can_approve: false,
  can_deny: false,
});

const people = [{ id: 1, name: 'Sara', role: 'owner', voice_enabled: true, voice_samples: 3, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'control centre' }];
const wait = (ms = 10) => act(() => vi.advanceTimersByTimeAsync(ms));
const settle = () => wait(SETTLE_MS + 50);

/** A core with these requests. A decision about one of them is stored and answered like there. */
function coreWith(...given: AppApproval[]) {
  const state = { requests: given };
  const core = mockCore({ '/people': people, '/approvals': () => state.requests });
  const store = (next: AppApproval) => {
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
const look = (request: AppApproval = door) => press(new RegExp(`^(Ansehen|View): .*: ${request.tool}$`));
const details = () => screen.getByRole('region', { name: /^(Einzelheiten zu|Details of): / });
const texts = MESSAGES.de.approvals;
const yes = () => screen.queryByRole('button', { name: /^(Ja, einmal ausführen|Yes, carry out once)$/ });
const renew = () => screen.queryByRole('button', { name: /^(Neu entscheiden|Decide anew)$/ });
const alerts = () => screen.queryAllByRole('alert').map((alert) => alert.textContent);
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

  test('has a text for every reason to hold a call, also for one the core learns later', () => {
    const policy = source('approvals/policy.py');
    const pairs = [...policy.matchAll(/"(?:allow|confirm|owner|refuse)"\)?, "([a-z ]+)"/g), ...policy.matchAll(/(?:default\)|chosen), "([a-z ]+)"/g)];
    const reasons = new Set([...pairs.map(([, reason]) => reason!).filter((reason) => !['confirm', 'owner'].includes(reason)), 'rule']);
    // These let a call run or refuse it, so no request has them.
    const neverHeld = ['builtin', 'known', 'device', 'unknown target'];
    expect([...reasons].sort()).toEqual([...Object.keys(texts.reasons), ...neverHeld].sort());
    for (const { approvals } of Object.values(MESSAGES)) expect(Object.keys(approvals.reasons)).toEqual(Object.keys(texts.reasons));
  });
});

test('has a text for every reason the core gives for a request that became invalid', () => {
  const core = join(dirname(fileURLToPath(import.meta.url)), '../../../../core/src/pebbo/approvals');
  const [service, storage] = ['service.py', 'storage.py'].map((file) => readFileSync(join(core, file), 'utf8'));
  const returned = (from: string, to: string) => {
    const part = service!.slice(service!.indexOf(from), service!.indexOf(to));
    return [...part.matchAll(/return "([a-z ]+)"/g)].map(([, code]) => code!);
  };
  const codes = new Set([
    ...returned('def ended(', 'await self._run('),
    ...returned('def _changed(', 'def _pairing_stands('),
    ...[...storage!.matchAll(/status = 'invalid', outcome = '(\w+)'/g)].map(([, code]) => code!),
    ...[...(service! + storage!).matchAll(/_close\([^)]*"invalid"[^)]*"(\w+)"\)/g)].map(([, code]) => code!),
    // Returned by its name.
    ...(/return NOT_APPROVABLE$/m.test(service!) ? [/^NOT_APPROVABLE = "(.*)"$/m.exec(service!)![1]!] : []),
  ]);
  expect(codes).toContain('voice');
  expect(codes).toContain('not approvable');
  expect([...codes].sort()).toEqual(Object.keys(texts.invalid).sort());
  expect(Object.keys(MESSAGES.en.approvals.invalid)).toEqual(Object.keys(texts.invalid));
});

test.each(['de', 'en'] as const)('says in %s why a request became invalid, in the list and as the answer to a yes', async (language) => {
  const { approvals } = MESSAGES[language];
  const codes = Object.keys(approvals.invalid);
  // A later core can send others, also ones that every object has.
  const later = ['', 'a later reason', 'constructor'];
  const core = coreWith(door, ...[...codes, ...later].map((code, index) => closed({ ...door, id: index + 1 }, 'invalid', code)));
  await open('approvals', language);
  const list = within(screen.getByRole('region', { name: approvals.recent }));
  for (const code of codes) expect(list.getByText(approvals.invalid[code]!)).toBeDefined();
  expect(list.getAllByText(approvals.results.invalid)).toHaveLength(later.length);
  expect(list.getAllByText(approvals.states.invalid)).toHaveLength(codes.length + later.length);
  expect(document.body.textContent).not.toMatch(/a later reason|constructor|Jonas|Haustür/);

  core.answers[`POST /approvals/${door.id}`] = () => closed(door, 'invalid', 'routine');
  look();
  await settle();
  fireEvent.click(yes()!);
  await wait();
  expect(details().textContent).toContain(approvals.invalid.routine);
  expect(document.querySelector('.notice')!.textContent).toContain(approvals.invalid.routine);
});

test('a restored request might already have run', () => {
  const restored = { ...closed(door, 'failed', 'restart'), dispatch: 'unknown' as const };
  expect(resultOf(restored, MESSAGES.de)).toBe(texts.invalid.restart);
  expect(resultOf(restored, MESSAGES.en)).toBe(MESSAGES.en.approvals.invalid.restart);
  expect(texts.invalid.restart).toMatch(/unklar/);
  expect(MESSAGES.en.approvals.invalid.restart).toMatch(/unknown/);
});

test('an unreadable inventory does not mean a device changed', () => {
  expect(texts.invalid['no overview']).toMatch(/Geräte gerade nicht/);
  expect(MESSAGES.en.approvals.invalid['no overview']).toMatch(/could not read/);
});

test('the end of a routine does not promise that the step asks again', () => {
  // Its approval can cover the step. Resuming renews that only in the control centre, not in the chat.
  expect(texts.invalid.routine).toMatch(/ausgeführt\. Läuft sie später wieder, hängt es von ihrer Freigabe ab, ob der Schritt erneut fragt\.$/);
  expect(MESSAGES.en.approvals.invalid.routine).toMatch(/carried out\. If it runs again later, its approval decides whether the step asks again\.$/);
});

test('a reason or a kind of device this page does not know shows as the core named it', async () => {
  coreWith({ ...door, reason: 'constructor', targets: [{ ...door.targets[0]!, domain: 'toString' }] });
  await open();
  look();
  expect(details().textContent).toContain(texts.reasonOther('constructor'));
  expect(details().textContent).toContain('(toString');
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
  expect(details().textContent).toContain(texts.noOwnTargets);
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

test('says when a number is too large to be shown exactly', async () => {
  const large = JSON.parse('{"a":[9007199254740993],"b":1e999}') as Record<string, unknown>;
  expect([isRounded(large), isRounded({ a: [2 ** 53 - 1, 0.1, 'x', null] })]).toEqual([true, false]);
  expect(exact(large.b)).toBe('"∞"');
  coreWith({ ...door, arguments: large }, script);
  await open();
  look();
  expect(details().textContent).toContain(texts.roundedArguments);
  look(script);
  expect(details().textContent).not.toContain(texts.roundedArguments);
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
  expect(said).toContain(`${approvals.name(1, createFormat(language).time(door.created_at))}: ${approvals.results[state]}`);
  expect(joined(said).filter(wakesPebbo)).toEqual([]);
});

test.each([
  [closed(door, 'done', 'done'), 'done'],
  [closed(door, 'failed', 'failed'), 'unknown'],
  [{ ...closed(door, 'failed'), dispatch: 'rejected' }, 'failed'],
  [{ ...closed(door, 'failed'), dispatch: 'not_sent' }, 'notSent'],
  [{ ...closed(door, 'failed'), dispatch: 'unknown' }, 'unknown'],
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

test.each(['de', 'en'] as const)('keeps a lost reply distinct from an unsent call in %s', async (language) => {
  const legacy = closed(door, 'failed', 'failed');
  delete legacy.dispatch;
  coreWith(legacy, { ...closed(script, 'failed'), dispatch: 'not_sent' }, { ...closed(door, 'failed'), id: 33, dispatch: 'rejected' });
  await open('approvals', language);
  const { results } = MESSAGES[language].approvals;
  for (const text of [results.unknown, results.notSent, results.failed]) expect(screen.getByText(text)).toBeDefined();
  expect(yes()).toBeNull();
});

test('tells every end state apart, and none of them can be decided', async () => {
  const ends = APPROVAL_STATUSES.filter((status) => status !== 'pending' && status !== 'executing');
  coreWith(...ends.map((status, index) => closed({ ...door, id: index + 1 }, status)), { ...closed(door, 'done'), id: 99, status: 'new' as AppApproval['status'] });
  await open();
  const list = within(screen.getByRole('region', { name: texts.recent }));
  for (const state of [...ends, 'other'] as const) expect(list.getByText(texts.states[state === 'failed' ? 'unknown' : state])).toBeDefined();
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
  // A click that came too early starts the wait again.
  await wait(200);
  fireEvent.click(no()!);
  expect(core.sent()).toHaveLength(1);
  await settle();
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
    expect(alerts()).toEqual([expect.stringContaining(texts.unclear)]);
    expect(details().textContent).toContain(texts.stillOpen);
    expect(screen.getByRole('region', { name: texts.open }).textContent).toContain(texts.unclearRow);
    await wait(20_000);
    expect(core.sent()).toHaveLength(1);
    expect([yes(), no()]).toEqual([null, null]);
    press(texts.renew);
    await settle();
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
    fireEvent.click(renew()!);
    await wait(4100);
    expect(yes()).toBeNull();
    core.answers['/approvals'] = () => [door];
    await wait(4100);
    await settle();
    expect(details().textContent).toContain(texts.stillOpen);
    expect(core.sent()).toHaveLength(1);
    press(texts.renew);
    expect(document.activeElement).toBe(details());
    expect(yes()!.getAttribute('aria-disabled')).toBe('true');
    await settle();
    expect(yes()!.getAttribute('aria-disabled')).toBe('false');
  });

  test.each([
    ['no answer', refuse(500)],
    ['a refusal', refuse(422)],
  ])('after %s, held or repeated keys and clicks do not decide again', async (_, answer) => {
    const core = coreWith(door);
    core.answers[`POST /approvals/${door.id}`] = answer;
    await open();
    look();
    await settle();
    const first = yes()!;
    press(texts.approve);
    // What a browser does while Enter is held: a click on whatever has the focus, unless it was stopped.
    const hold = () => {
      const target = document.activeElement!;
      if (fireEvent.keyDown(target, { key: 'Enter', repeat: true }) && target.matches('button')) fireEvent.click(target, { detail: 0 });
    };
    for (let count = 0; count < 60; count++) {
      hold();
      await wait(33);
    }
    fireEvent.click(first, { detail: 0 });
    expect(core.sent()).toHaveLength(1);
    expect(document.activeElement).toBe(details());
    expect(renew()).not.toBeNull();
    // Someone goes on clicking, faster than anyone can read.
    fireEvent.click(renew()!, { detail: 1 });
    for (let count = 0; count < 20; count++) {
      fireEvent.click(yes()!, { detail: count % 2 });
      await wait(SETTLE_MS / 2);
    }
    expect(core.sent()).toHaveLength(1);
    // Looking elsewhere in between does not allow it either.
    await settle();
    fireEvent.click(yes()!);
    await wait();
    expect(core.sent()).toHaveLength(2);
    press(texts.close);
    look();
    await settle();
    expect([yes(), no()]).toEqual([null, null]);
  });

  test.each(['Enter', ' '])('a key (%j) that is still held decides nothing, even on an unlocked button', async (key) => {
    const core = coreWith(door);
    core.answers[`POST /approvals/${door.id}`] = refuse(500);
    await open();
    look();
    await settle();
    // False when the page stops the browser from clicking.
    const clicks = (repeat: boolean) => fireEvent.keyDown(document.activeElement!, { key, repeat });
    yes()!.focus();
    expect(clicks(true)).toBe(false);
    expect(clicks(false)).toBe(true);
    press(texts.approve);
    await settle();
    renew()!.focus();
    expect(clicks(true)).toBe(false);
    expect(clicks(false)).toBe(true);
    expect(core.sent()).toHaveLength(1);
  });

  test('a success about another request leaves the warning, and each message names its request', async () => {
    const core = coreWith(door, script);
    core.answers[`POST /approvals/${door.id}`] = refuse(500);
    await open();
    look();
    await settle();
    press(texts.approve);
    await wait();
    look(script);
    await settle();
    press(texts.deny);
    await wait();
    const name = (request: AppApproval, number: number) => texts.name(number, createFormat('de').time(request.created_at));
    expect(screen.getByText(`${name(script, 2)}: ${texts.results.denied}`)).toBeDefined();
    expect(alerts()).toEqual([`${name(door, 1)}: ${texts.unclear}`]);
    // Closing the message does not make the request forget it.
    press(`${MESSAGES.de.common.dismiss}: ${name(door, 1)}`);
    await wait();
    expect(alerts()).toEqual([]);
    expect(screen.getByRole('region', { name: texts.open }).textContent).toContain(texts.unclearRow);
  });

  test('a late result does not look like that of the request on the screen', async () => {
    const core = coreWith(door, script);
    let answer = () => {};
    core.answers[`POST /approvals/${door.id}`] = () => new Promise((done) => (answer = () => done(core.store(closed(door, 'done')))));
    await open();
    look();
    await settle();
    press(texts.approve);
    look(script);
    await settle();
    press(texts.deny);
    await wait(6000);
    answer();
    await wait();
    const notice = screen.getByText(texts.results.done, { exact: false, selector: '.notice' });
    expect(notice.textContent).toBe(`${texts.name(1, createFormat('de').time(door.created_at))}: ${texts.results.done}`);
    expect(details().textContent).toContain(texts.results.denied);
  });

  test.each(['de', 'en'] as const)('in %s, a lost answer shows in another section without content, and the result follows', async (language) => {
    const core = coreWith(door, script);
    const { approvals, routines, common } = MESSAGES[language];
    const lose: (() => void)[] = [];
    for (const { id } of [door, script]) {
      core.answers[`POST /approvals/${id}`] = () => new Promise((done) => lose.push(() => done(new Response(null, { status: 502 }))));
    }
    const view = await open('approvals', language);
    for (const request of [door, script]) {
      look(request);
      await settle();
      press(approvals.approve);
    }
    view.rerender(page('people'));
    await wait();
    const said = listen(language);
    for (const fail of lose) fail();
    await wait();
    expect(alerts()).toEqual([expect.stringContaining(approvals.unclear), expect.stringContaining(approvals.unclear)]);
    const name = (request: AppApproval, number: number) => approvals.name(number, createFormat(language).time(request.created_at));
    // Each can be closed by itself, and the button says which one it closes.
    for (const area of [name(door, 1), name(script, 2)]) expect(button(`${common.dismiss}: ${area}`)).toBeDefined();
    expect(screen.getAllByRole('link', { name: routines.toApprovals }).length).toBeGreaterThanOrEqual(2);

    core.store({ ...door, status: 'executing', can_approve: false, can_deny: false });
    await wait(4100);
    expect(alerts()).toHaveLength(1);
    core.store(closed(door, 'done', 'done'));
    await wait(4100);
    core.store(closed(script, 'failed', 'interrupted'));
    await wait(4100);
    expect(alerts()).toEqual([]);
    expect(said.filter((text) => /: (Freigegeben|Approved)/.test(text))).toEqual([
      `${name(door, 1)}: ${approvals.results.executing}`,
      `${name(door, 1)}: ${approvals.results.done}`,
      `${name(script, 2)}: ${approvals.results.unknown}`,
    ]);
    expect(said.join(' ') + document.body.textContent).not.toMatch(/Jonas|Haustür|zuhause/);
    expect(joined(said).filter(wakesPebbo)).toEqual([]);
    expect(core.sent()).toHaveLength(2);
  });

  test.each([
    ['the core answers 404 to the yes', refuse(404, 'Diese Freigabe gibt es nicht.')],
    ['the answer is lost', unreachable],
  ])('a request that is gone after a yes may have run (%s)', async (_, answer) => {
    // The core removes a request with the person it names, also while its call runs.
    const core = coreWith(door);
    core.answers[`POST /approvals/${door.id}`] = () => {
      core.state.requests = [];
      return answer();
    };
    await open();
    look();
    await settle();
    press(texts.approve);
    await wait();
    expect(alerts()).toEqual([expect.stringContaining(texts.vanished)]);
    expect(details().textContent).toContain(texts.vanished);
    expect(document.body.textContent).not.toMatch(/nichts ausgeführt|Freigabe gibt es nicht/);
    // Nothing of the old request shows again, and nothing invites to repeat it.
    expect(document.body.textContent).not.toMatch(/Jonas|Haustür|zuhause|sichert das Zuhause/);
    expect(within(details()).getAllByRole('button').map((each) => each.textContent)).toEqual([texts.close]);
    expect([texts.vanished, MESSAGES.en.approvals.vanished].join()).not.toMatch(/nochmal|erneut|neu fragen|again/);
    await wait(20_000);
    expect(alerts()).toHaveLength(1);
  });

  test('a no that finds nothing does not hide the earlier yes', async () => {
    const core = coreWith(door);
    core.answers[`POST /approvals/${door.id}`] = refuse(500);
    await open();
    look();
    await settle();
    press(texts.approve);
    await wait();
    core.answers[`POST /approvals/${door.id}`] = () => {
      core.state.requests = [];
      return refuse(404, 'Diese Freigabe gibt es nicht.')();
    };
    await settle();
    press(texts.renew);
    await settle();
    press(texts.deny);
    await wait();
    expect(alerts()).toEqual([expect.stringContaining(texts.vanished)]);
  });
});

test.each([
  ['de', 403, 'Diese Freigabe kannst du nicht erteilen.', 'Diese Freigabe kannst du nicht erteilen.'],
  ['en', 403, 'Diese Freigabe kannst du nicht erteilen.', 'You cannot give this approval.'],
  ['en', 409, 'Diese Freigabe ist nicht mehr offen.', 'This approval is no longer open.'],
] as const)('says in %s that the core refused (%i) and shows what holds now', async (language, status, detail, message) => {
  const core = coreWith(door);
  core.answers[`POST /approvals/${door.id}`] = () => {
    core.state.requests = [status === 403 ? { ...door, can_approve: false } : closed(door, 'expired')];
    return refuse(status, detail)();
  };
  await open('approvals', language);
  const { approvals } = MESSAGES[language];
  look();
  await settle();
  press(approvals.approve);
  await wait();
  expect(screen.getByRole('alert').textContent).toContain(message);
  expect(details().textContent).toContain(status === 403 ? approvals.denyOnly : approvals.results.expired);
  expect(details().textContent).not.toContain(approvals.stillOpen);
  expect(yes()).toBeNull();
  expect(document.activeElement).toBe(details());
});

test('a no to a request that is gone claims nothing about what became of it', async () => {
  const core = coreWith(door);
  core.answers[`POST /approvals/${door.id}`] = () => {
    core.state.requests = [];
    return refuse(404, 'Diese Freigabe gibt es nicht.')();
  };
  await open();
  look();
  await settle();
  press(texts.deny);
  await wait();
  expect(alerts()).toEqual([expect.stringContaining(texts.gone)]);
  expect(details().textContent).toContain(texts.gone);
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
    await wait(3300);
    expect(yes()).toBeNull();
    expect(document.activeElement).toBe(details());
    // The no has moved to where the yes was.
    fireEvent.click(no()!);
    await wait();
    expect(core.sent()).toEqual([]);
    await settle();
    fireEvent.click(no()!);
    await wait();
    expect(core.sent().map(({ body }) => body)).toEqual([{ approve: false }]);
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

  test('the focus stays in the details the moment the time runs out, before the next refresh', async () => {
    const core = coreWith({ ...door, expires_at: seconds + 2 });
    await open();
    look();
    await settle();
    yes()!.focus();
    const asked = core.calls.length;
    await wait(1500);
    expect(yes()).toBeNull();
    expect(core.calls).toHaveLength(asked);
    expect(document.activeElement).toBe(details());
  });

  test('the time runs out by itself, also without an answer of the core', async () => {
    const core = coreWith({ ...door, expires_at: seconds + 5 });
    await open();
    look();
    await settle();
    core.answers['/approvals'] = unreachable;
    yes()!.focus();
    await wait(5000);
    expect([yes(), no()]).toEqual([null, null]);
    expect(document.activeElement).toBe(details());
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
    expect(screen.getByText(texts.results.done, { exact: false })).toBeDefined();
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
    id: 4, version: 'v', person_id: 1, name: 'Abend', text: '', description: 'Abends', trigger: { type: 'time', at: '20:00' }, conditions: [], status: 'active', waiting_for_owner: false,
    needs_owner: true, cooldown_minutes: 15, daily_limit: 6, created_at: seconds - 1000, last_run_at: seconds - 60,
  };
  const run = (outcome: string) => ({
    id: 5, routine_id: 4, started_at: seconds - 60, trigger: 'Abend', conditions: [], actions: [{ text: 'Haustür aufschliessen', ok: false, outcome }],
    result: 'failed', dry_run: false,
  });
  const step: AppApproval = { ...door, origin: 'routine:4' };
  const { routines } = MESSAGES.de;

  async function log(outcome: string, ...requests: AppApproval[]) {
    const core = coreWith(...requests);
    core.answers['/routines'] = [routine];
    core.answers['/routine-runs'] = [run(outcome)];
    await open('routines');
    return core;
  }

  test.each([
    ['can be decided now', [step], routines.heldOpen],
    ['waits for someone else', [{ ...step, can_approve: false }], routines.heldOther],
    ['is running', [{ ...step, status: 'executing', can_approve: false }], routines.heldRunning],
    ['was carried out', [closed(step, 'done', 'done')], routines.heldApproved],
    ['failed after a yes', [closed(step, 'failed', 'failed')], routines.heldApproved],
    ['was cut off after a yes', [closed(step, 'failed', 'interrupted')], routines.heldApproved],
    ['ended with a restart, perhaps without any yes', [{ ...closed(step, 'failed', 'restart'), dispatch: 'unknown' }], routines.heldRestart],
    ['has expired', [{ ...step, expires_at: seconds - 1 }], routines.heldClosed],
    ['was turned down', [closed(step, 'denied')], routines.heldClosed],
    ['belonged to a deleted routine of that number', [{ ...step, created_at: routine.created_at - 1 }], routines.heldClosed],
    ['belongs to another routine', [{ ...step, origin: 'routine:41' }], routines.heldClosed],
  ] as [string, AppApproval[], string][])('says that a request %s, and neither that it is this step nor that nothing happened', async (_, requests, text) => {
    const core = await log('held', ...requests);
    press(`${routines.log}: Abend`);
    const said = screen.getByText(text, { exact: false }).textContent!;
    expect(said).toContain(routines.held);
    for (const other of [routines.heldOpen, routines.heldOther, routines.heldRunning, routines.heldApproved, routines.heldRestart, routines.heldClosed]) {
      expect(said.includes(other), other).toBe(other === text);
    }
    expect(document.body.textContent).not.toMatch(/nicht nachträglich|nicht ausgeführt/);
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

  test('says that one request ran while another waits', async () => {
    await log('held', closed({ ...step, id: 3 }, 'done'), step);
    press(`${routines.log}: Abend`);
    expect(screen.getByText(`${routines.heldOpen} ${routines.heldApproved}`, { exact: false })).toBeDefined();
  });

  test.each(['de', 'en'] as const)('says in %s that the core checks the routine again', async (language) => {
    coreWith(step, script);
    await open('approvals', language);
    const { approvals } = MESSAGES[language];
    look();
    expect(details().textContent).toContain(approvals.onceRoutine);
    expect(details().textContent).not.toContain(approvals.once);
    look(script);
    expect(details().textContent).toContain(approvals.once);
  });
});

describe('outside the details', () => {
  const link = () => screen.getAllByRole('link', { name: MESSAGES.de.routines.toApprovals })[0]!;
  const title = () => screen.getByRole('heading', { level: 1 });

  test('the focus on the hint goes to the title when the last request runs out', async () => {
    const core = coreWith({ ...door, expires_at: seconds + 2 });
    await open('people');
    link().focus();
    const asked = core.calls.length;
    await wait(2500);
    expect(screen.queryByRole('link', { name: MESSAGES.de.routines.toApprovals })).toBeNull();
    // By the clock alone, before any refresh.
    expect(core.calls).toHaveLength(asked);
    expect(document.activeElement).toBe(title());
  });

  test('the hint that goes takes no focus from anything else', async () => {
    coreWith({ ...door, expires_at: seconds + 2 });
    await open('people');
    link().focus();
    const other = screen.getAllByRole('button').find((each) => each !== document.activeElement)!;
    other.focus();
    await wait(2500);
    expect(document.activeElement).toBe(other);
  });

  /** A yes without an answer, then a look at `section`. The core learns the result later. */
  async function unclear(section: Section) {
    const core = coreWith(door);
    core.answers[`POST /approvals/${door.id}`] = refuse(500);
    const view = await open();
    look();
    await settle();
    press(texts.approve);
    await wait();
    view.rerender(page(section));
    await wait();
    const alert = screen.getByRole('alert');
    return { alert, comes: () => core.store(closed(door, 'done', 'done')) };
  }

  test.each(['button', 'a'])('the focus in a warning (%s) goes to the title when the result comes in another section', async (control) => {
    const { alert, comes } = await unclear('people');
    alert.querySelector<HTMLElement>(control)!.focus();
    expect(alert.contains(document.activeElement)).toBe(true);
    comes();
    await wait(4100);
    expect(alerts()).toEqual([]);
    expect(document.activeElement).toBe(title());
  });

  test('the focus in a warning goes to the request when the result comes beside its details', async () => {
    const { alert, comes } = await unclear('approvals');
    alert.querySelector('button')!.focus();
    comes();
    await wait(4100);
    expect(alerts()).toEqual([]);
    expect(document.activeElement).toBe(details());
  });

  /** What a click on plain text does. */
  const letGo = () => (document.activeElement as HTMLElement).blur();

  test('the result of an unclear answer moves nobody who was not on the warning', async () => {
    const { comes } = await unclear('approvals');
    letGo();
    comes();
    await wait(4100);
    expect(alerts()).toEqual([]);
    expect(document.activeElement).toBe(document.body);
  });

  test('the answer to a yes moves nobody who has left the button', async () => {
    const core = coreWith(door);
    let answer = () => {};
    core.answers[`POST /approvals/${door.id}`] = () => new Promise((done) => (answer = () => done(core.store(closed(door, 'done', 'done')))));
    await open();
    look();
    await settle();
    yes()!.focus();
    press(texts.approve);
    await wait();
    letGo();
    answer();
    await wait();
    expect(details().textContent).toContain(texts.results.done);
    expect(document.activeElement).toBe(document.body);
  });

  test('the focus on the row of a request stays near when the answer closes it before the list is read', async () => {
    const core = coreWith(door, script);
    let answer = () => {};
    core.answers[`POST /approvals/${door.id}`] = () => new Promise((done) => (answer = () => done(core.store(closed(door, 'done', 'done')))));
    await open();
    look();
    await settle();
    press(texts.approve);
    await wait();
    const row = screen.getByRole('button', { name: new RegExp(`^Ansehen: .*: ${door.tool}$`) });
    row.focus();
    let list = () => {};
    core.answers['/approvals'] = () => new Promise((done) => (list = () => done(core.state.requests)));
    answer();
    await wait();
    // The answer alone took the row away.
    expect(row.isConnected).toBe(false);
    expect(document.activeElement).not.toBe(document.body);
    const place = document.activeElement;
    list();
    await wait();
    expect(document.activeElement).toBe(place);
  });

  // The browser reports a blur when someone goes to another window, but the focus stays where it is.
  test('the focus on the hint goes to the title also while another window is in front', async () => {
    coreWith({ ...door, expires_at: seconds + 2 });
    await open('people');
    link().focus();
    fireEvent.blur(link());
    await wait(2500);
    expect(document.activeElement).toBe(title());
  });

  test('the focus on a button goes to the request also while another window is in front', async () => {
    const core = coreWith({ ...door, expires_at: seconds + 2 });
    await open();
    look();
    await settle();
    yes()!.focus();
    fireEvent.blur(yes()!);
    const asked = core.calls.length;
    await wait(1700);
    // By the clock alone, before any refresh.
    expect(core.calls).toHaveLength(asked);
    expect(yes()).toBeNull();
    expect(document.activeElement).toBe(details());
  });
});

test('the result of one request stays in view when another one follows, and goes after its own time', async () => {
  coreWith(door, script);
  await open();
  const shown = () => document.querySelector('.notice')!.textContent;
  for (const request of [door, script]) {
    look(request);
    await settle();
    press(texts.approve);
    await wait();
  }
  const name = (request: AppApproval, number: number) => texts.name(number, createFormat('de').time(request.created_at));
  const [first, second] = [`${name(door, 1)}: ${texts.results.done}`, `${name(script, 2)}: ${texts.results.done}`];
  expect(shown()).toBe(first + second);
  // Only what is new is read out.
  expect(document.querySelector('.notice')!.getAttribute('aria-atomic')).toBe('false');
  await wait(4500);
  expect(shown()).toBe(second);
  await wait(1000);
  expect(shown()).toBe('');
});

describe('what moves the buttons from above locks them', () => {
  const locked = () => yes()!.getAttribute('aria-disabled');

  test('a new voice that introduced itself', async () => {
    const core = coreWith(door);
    await open();
    look();
    await settle();
    expect(locked()).toBe('false');
    core.answers['/voice-claims'] = [{ id: 5, claimed_name: 'Mia', person_id: null, created_at: seconds, outdated: false, agreed: true, candidates: [1] }];
    await wait(3300);
    expect(screen.getByText(/Eine neue Stimme/)).toBeDefined();
    expect(locked()).toBe('true');
    fireEvent.click(yes()!);
    expect(core.sent()).toEqual([]);
    await settle();
    expect(locked()).toBe('false');
  });

  test('the note at another request that its answer is unclear', async () => {
    const core = coreWith(door, script);
    let lose = () => {};
    core.answers[`POST /approvals/${door.id}`] = () => new Promise((_, fail) => (lose = () => fail(new TypeError('lost'))));
    await open();
    look();
    await settle();
    press(texts.approve);
    look(script);
    await settle();
    expect(locked()).toBe('false');
    lose();
    await wait();
    expect(screen.getByText(texts.unclearRow)).toBeDefined();
    expect(locked()).toBe('true');
    fireEvent.click(yes()!);
    expect(core.sent()).toHaveLength(1);
  });
});
