/** The app's connection over a relay, against a relay and a Pebbo in memory. */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import type { RelayCoreMessage } from '@pebbo/contracts';
import { FakeRelay, random, RELAY_ADDRESS, RelayedPebbo } from '../test/relay';
import { RelayLine } from './line';
import { PhoneSession } from './session';

const TOKEN = 'synthetic-token-of-a-made-up-phone';
const answers = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>();
let clock = 0;
let pebbo: RelayedPebbo;
let relay: FakeRelay;
let line: RelayLine;

const lineTo = (other: Partial<ConstructorParameters<typeof RelayLine>[0]> = {}) =>
  new RelayLine(
    { ...pebbo.admit(TOKEN), token: TOKEN, identity: pebbo.identity, ...other },
    { open: relay.open, random, now: () => clock },
  );
const get = (path = '/api/app/reminders') => line.request('GET', path, null);
/** What was asked has arrived by now. */
const passed = () => new Promise((resolve) => setTimeout(resolve, 20));
const code = (promise: Promise<unknown>) => promise.then(() => 'no error', (error: { code?: string }) => error.code);

beforeEach(() => {
  clock = 0;
  answers.mockReset().mockImplementation(async (url, init) => Response.json({ url, method: init?.method }));
  pebbo = new RelayedPebbo('http://192.168.1.20:8100', answers);
  relay = new FakeRelay([pebbo]);
  line = lineTo();
});

afterEach(() => {
  line.close();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

test('asks its own Pebbo over one connection, and the relay reads nothing of it', async () => {
  const [first, second] = await Promise.all([get('/api/app/me'), line.request('POST', '/api/app/chat', '{"text":"Geheimnis"}')]);
  expect(first).toEqual({ status: 200, body: JSON.stringify({ url: `${pebbo.address}/api/app/me`, method: 'GET' }) });
  expect(second.status).toBe(200);
  expect(answers.mock.calls[1]?.[1]).toMatchObject({ body: '{"text":"Geheimnis"}' });
  expect(relay.opened).toEqual([`${RELAY_ADDRESS}/v1/phone`]);
  const { route, access } = JSON.parse(relay.seen[0]!) as { route: string; access: string };
  expect({ route, access }).toEqual({ route: pebbo.route, access: pebbo.admitted[0]!.access });
  const passed = relay.seen.join('\n');
  for (const hidden of [TOKEN, 'Geheimnis', '/api/app']) expect(passed).not.toContain(hidden);
});

describe('sends nothing but its hello', () => {
  test.each([
    ['another Pebbo', () => ({ identity: new RelayedPebbo('', answers).identity }), undefined],
    ['a changed key', () => ({}), 10],
    ['a changed signature', () => ({}), 80],
  ])('to %s', async (_, other, at) => {
    line = lineTo(other());
    if (at) pebbo.forged = (offer) => offer.map((byte, index) => (index === at ? byte ^ 1 : byte));
    expect(await code(get())).toBe('relayUntrusted');
    expect(relay.seen).toHaveLength(2); // Who the phone wants to reach, and the hello.
    expect(relay.standing).toHaveLength(0);
    expect(answers).not.toHaveBeenCalled();
  });
});

describe('what the relay makes up', () => {
  test.each([
    ['text after its answer', '{"type":"ended","reason":"unpaired"}'],
    ['a frame of its own', Uint8Array.of(1, 3, ...new Uint8Array(200))],
    ['nothing', new Uint8Array()],
  ])('ends the connection and never the pairing: %s', async (_, made) => {
    await get();
    pebbo.instead = () => 'silence';
    const asked = code(line.request('POST', '/api/app/chat', '{}'));
    await passed();
    relay.standing[0]!.deliver(made);
    expect(await asked).toBe('timeout');
    pebbo.instead = undefined;
    expect((await get()).status).toBe(200);
  });

  test.each([
    [4404, 'relayDown'],
    [4406, 'relayVersion'],
    [4410, 'relayDown'],
    [4429, 'relayDown'],
    [1006, 'relayDown'],
  ])('is only a hint: %i', async (refusal, expected) => {
    relay.refuses = refusal;
    expect(await code(get())).toBe(expected);
    relay.refuses = undefined;
    expect((await get()).status).toBe(200);
  });

  test('is not taken for the answer that the connection stands', async () => {
    const asked = code(get());
    relay.connections[0]!.deliver('{"v":1,"ready":false}');
    expect(await asked).toBe('relayDown');
  });
});

describe('the end of the pairing', () => {
  test('counts if the core says it inside the session', async () => {
    await get();
    pebbo.instead = () => 'silence';
    const asked = code(get());
    await passed();
    relay.standing[0]!.finish('unpaired');
    expect(await asked).toBe('ended');
    // It is over, so nobody is asked again.
    expect(await code(get())).toBe('ended');
    expect(relay.opened).toHaveLength(1);
  });

  test('counts also if nobody was asking', async () => {
    await get();
    relay.standing[0]!.finish('unpaired');
    await passed();
    expect(await code(get())).toBe('ended');
    expect(relay.opened).toHaveLength(1);
  });

  test('counts if the core does not take the token', async () => {
    pebbo.admitted[0]!.token = 'another';
    expect(await code(get())).toBe('ended');
  });

  test('counts if an answer refuses the phone', async () => {
    answers.mockResolvedValue(Response.json({}, { status: 401 }));
    expect(await code(get())).toBe('ended');
  });

  test.each(['expired', 'stopped'] as const)('is not meant by %s', async (reason) => {
    await get();
    relay.standing[0]!.finish(reason);
    expect((await get()).status).toBe(200);
    expect(relay.opened).toHaveLength(2);
  });

  test('is the success of unpairing', async () => {
    expect(await line.request('DELETE', '/api/app/me', null)).toEqual({ status: 204, body: null });
  });

  test('is asked for again if the connection breaks before', async () => {
    let first = true;
    pebbo.instead = () => (first ? ((first = false), 'cut') : undefined);
    expect(await line.request('DELETE', '/api/app/me', null)).toEqual({ status: 204, body: null });
    expect(relay.opened).toHaveLength(2);
  });
});

describe('a connection that breaks', () => {
  test('repeats what is only read, once', async () => {
    let cuts = 1;
    pebbo.instead = () => (cuts-- > 0 ? 'cut' : undefined);
    expect((await get()).status).toBe(200);
    expect(pebbo.calls).toEqual(['GET /reminders', 'GET /reminders']);
    cuts = 2;
    expect(await code(get())).toBe('relayDown');
  });

  test.each(['POST', 'PUT', 'DELETE'] as const)('never repeats a %s, and says that nobody knows', async (method) => {
    pebbo.instead = () => 'cut';
    expect(await code(line.request(method, '/api/app/reminders/3', null))).toBe('timeout');
    expect(pebbo.calls).toHaveLength(1);
  });

  test('sends what was not sent yet over the next one', async () => {
    await get();
    relay.cut();
    expect((await line.request('POST', '/api/app/chat', '{}')).status).toBe(200);
    expect(pebbo.calls).toEqual(['GET /reminders', 'POST /chat']);
  });

  test('is given up if nobody answers', async () => {
    vi.useFakeTimers();
    const asked = code(get());
    relay.connections[0]!.send = () => undefined;
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await asked).toBe('relayDown');
    expect(relay.standing).toHaveLength(0);
  });

  test('still brings the other answers after one that was given up', async () => {
    let arrive = (_: Response) => undefined as void;
    answers.mockImplementation(() => new Promise((resolve) => (arrive = resolve)));
    const giveUp = new AbortController();
    const first = code(line.request('GET', '/api/app/memories', null, giveUp.signal));
    await vi.waitFor(() => expect(pebbo.calls).toHaveLength(1));
    const late = arrive;
    const second = line.request('POST', '/api/app/chat', '{}');
    await vi.waitFor(() => expect(pebbo.calls).toHaveLength(2));
    giveUp.abort();
    expect(await first).toBe('timeout');
    late(Response.json('nobody waits'));
    await passed();
    arrive(Response.json('here'));
    expect(await second).toEqual({ status: 200, body: '"here"' });
    expect(relay.standing).toHaveLength(0);
  });

  test('still carries what waited for it when a new one begins', async () => {
    const asked = line.request('POST', '/api/app/chat', '{}');
    line.renew();
    const next = get();
    expect((await asked).status).toBe(200);
    expect((await next).status).toBe(200);
    expect(relay.opened).toHaveLength(2);
    await passed();
    expect(relay.standing).toHaveLength(1);
  });

  test('is replaced after a request that was given up', async () => {
    await get();
    pebbo.instead = () => 'silence';
    const giveUp = new AbortController();
    const asked = code(line.request('GET', '/api/app/memories', null, giveUp.signal));
    await passed();
    giveUp.abort();
    expect(await asked).toBe('timeout');
    pebbo.instead = undefined;
    expect((await get()).status).toBe(200);
    expect(relay.opened).toHaveLength(2);
    expect(relay.standing).toHaveLength(1);
  });
});

describe('a new session', () => {
  test('begins before the time is up, with new keys, while the last answer still arrives', async () => {
    let arrive = (_: Response) => undefined as void;
    answers.mockImplementationOnce(() => new Promise((resolve) => (arrive = resolve)));
    const slow = line.request('POST', '/api/app/chat', '{}');
    await vi.waitFor(() => expect(pebbo.calls).toHaveLength(1));
    clock = 569_000;
    await get();
    expect(relay.opened).toHaveLength(1);
    clock = 571_000;
    await get();
    expect(relay.opened).toHaveLength(2);
    expect(relay.standing).toHaveLength(2);
    arrive(Response.json('late'));
    expect(await slow).toEqual({ status: 200, body: '"late"' });
    expect(relay.standing).toHaveLength(1);
    const hellos = relay.seen.filter((frame) => frame.startsWith('\x01\x01'));
    expect(new Set(hellos).size).toBe(2);
  });

  test('begins before the messages are used up', async () => {
    await get();
    // session.test.ts counts down to it.
    vi.spyOn(PhoneSession.prototype, 'left', 'get').mockReturnValueOnce(0);
    await get();
    expect(relay.opened).toHaveLength(2);
  });

  test('is not asked for again and again', async () => {
    relay.refuses = 4404;
    for (let asked = 0; asked < 30; asked += 1) expect(await code(get())).toBe('relayDown');
    // The relay takes 20 in a minute.
    expect(relay.opened).toHaveLength(15);
    relay.refuses = undefined;
    clock = 60_001;
    expect((await get()).status).toBe(200);
  });

  test('follows after a minute without a question, when the connection was closed', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const asked = get();
    await vi.advanceTimersByTimeAsync(100);
    await asked;
    expect(relay.standing).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(relay.standing).toHaveLength(0);
  });
});

test.each([
  '/api/app/pair',
  '/api/app/relay',
  '/api/app/routines/3?version=abc',
  '/api/app/../control/phones',
  '/api/app//me',
  '/api/app/%2e%2e/control',
  '/api/control/phones',
  '/api/app',
])('goes nowhere with %s', async (path) => {
  expect(await code(get(path))).toBe('onlyAtHome');
  expect(relay.opened).toHaveLength(0);
});

test('a message that is too large ends nothing', async () => {
  await get();
  expect(await code(line.request('POST', '/api/app/chat', 'x'.repeat(70_000)))).toBe('failed');
  expect((await get()).status).toBe(200);
  expect(relay.opened).toHaveLength(1);
});

test('an answer to a question that was never asked ends the session', async () => {
  await get();
  const socket = relay.standing[0]!;
  const answer: RelayCoreMessage = { type: 'answer', secret: (socket as unknown as { secret: string }).secret, to: 7, status: 200, body: null };
  socket.say(answer);
  expect(socket.over).toBe(true);
});

test.each([
  ['random numbers', { random: () => { throw new Error('none'); } }],
  ['a socket', { open: () => { throw new Error('none'); } }],
])('without %s it is no way, and nothing is left behind', async (_, missing) => {
  vi.useFakeTimers();
  const other = { ...pebbo.admit(TOKEN), token: TOKEN, identity: pebbo.identity };
  line = new RelayLine(other, { open: relay.open, random, now: () => clock, ...missing });
  expect(await code(get())).toBe('relayDown');
  expect(vi.getTimerCount()).toBe(0);
});

test('closed before the connection stands, it says nothing to the relay and does not stay', async () => {
  const asked = code(get());
  await vi.waitFor(() => expect(relay.opened).toHaveLength(1));
  line.close();
  expect(await asked).toBe('relayDown');
  await passed();
  expect(relay.seen).toEqual([]);
  expect(relay.standing).toHaveLength(0);
});

test('closed, it asks nobody', async () => {
  await get();
  line.close();
  expect(relay.standing).toHaveLength(0);
  expect(await code(get())).toBe('relayDown');
});
