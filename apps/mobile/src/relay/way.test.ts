/** Which way a request takes: at home directly, otherwise over the relay, and never another one. */
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { myMessage } from '../chat';
import type { Fetch } from '../api/client';
import { createClient } from '../api/client';
import { errorCode } from '../errors';
import { FakeRelay, random, RelayedPebbo } from '../test/relay';
import { readAccess } from './access';
import { Way } from './way';

vi.mock('expo', () => ({ uuid: { v4: () => crypto.randomUUID() } }));

const ADDRESS = 'http://192.168.1.20:8100';
const TOKEN = 'synthetic-token';
type There = 'home' | 'nobody' | 'stranger' | 'router' | 'login';

let clock = 0;
let there: There;
/** What arrived at the address of the pairing in this network, and whether it named the token. */
let direct: string[];
/** Requests with the token break off, although a Pebbo is there. */
let breaks: boolean;
/** Answers in place of the one at the address. */
let slow: ((known: boolean) => Promise<Response> | undefined) | undefined;
let pebbo: RelayedPebbo;
let relay: FakeRelay;
let way: Way;
let client: ReturnType<typeof createClient>;

const REFUSED = { status: 401, headers: { 'WWW-Authenticate': 'Bearer' } };
const core: Fetch = async (url, init) => {
  if (new Headers(init?.headers).get('Authorization') !== `Bearer ${TOKEN}`) return Response.json({}, REFUSED);
  return init?.method === 'DELETE' ? new Response(null, { status: 204 }) : Response.json([url.replace(ADDRESS, '')]);
};

const network: Fetch = async (url, init) => {
  const known = new Headers(init?.headers).has('Authorization');
  direct.push(`${init?.method} ${url.replace(`${ADDRESS}/api/app`, '')}${known ? ' with token' : ''}`);
  const held = slow?.(known);
  if (held) return held;
  if (there === 'nobody' || (breaks && known)) throw new TypeError('Network request failed');
  if (there === 'stranger') return Response.json({}, REFUSED);
  if (there === 'login') return new Response('<html>', { status: 401, headers: { 'WWW-Authenticate': 'Basic' } });
  if (there === 'router') return new Response('<html>', { status: 200 });
  return core(url, init);
};

function start(on = true): void {
  const access = pebbo.admit(TOKEN);
  way = new Way({ address: ADDRESS, token: TOKEN, identity: pebbo.identity }, on ? access : undefined, {
    fetch: network,
    relay: { open: relay.open, random, now: () => clock },
  });
  client = createClient({ address: ADDRESS, token: TOKEN, fetch: way.fetch });
}

const code = (promise: Promise<unknown>) => promise.then(() => 'no error', errorCode);
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));

beforeEach(() => {
  clock = 1000;
  there = 'home';
  direct = [];
  breaks = false;
  slow = undefined;
  pebbo = new RelayedPebbo(ADDRESS, core);
  relay = new FakeRelay([pebbo]);
  start();
});

afterEach(() => way.close());

describe('without the relay', () => {
  test('nothing is different from before', async () => {
    way.close();
    start(false);
    expect(await client.reminders()).toEqual(['/api/app/reminders']);
    there = 'nobody';
    expect(await code(client.reminders())).toBe('offline');
    there = 'stranger';
    expect(await code(client.reminders())).toBe('unpaired');
    expect(direct).toEqual(['GET /reminders with token', 'GET /reminders with token', 'GET /reminders with token']);
    expect(relay.opened).toHaveLength(0);
  });
});

describe('at home', () => {
  test('asks first whether a Pebbo is there, without the token, and then only that one', async () => {
    await client.reminders();
    await client.memories();
    expect(direct).toEqual(['GET /me', 'GET /reminders with token', 'GET /memories with token']);
    expect(relay.opened).toHaveLength(0);
    expect(way.state).toEqual({ place: 'home', problem: undefined });
  });

  test('asks again after a while without an answer from there', async () => {
    await client.reminders();
    clock += 9_000;
    await client.reminders();
    clock += 11_000;
    await client.reminders();
    expect(direct.filter((call) => call === 'GET /me')).toHaveLength(2);
  });
});

describe('away from home', () => {
  test.each(['nobody', 'router', 'login'] as const)('takes the relay, and the token goes nowhere else: %s', async (who) => {
    there = who;
    expect(await client.reminders()).toEqual(['/api/app/reminders']);
    expect(direct).toEqual(['GET /me']);
    expect(pebbo.calls).toEqual(['GET /reminders']);
    expect(way.state).toEqual({ place: 'away', problem: undefined });
  });

  test('looks for home again beside the requests, and goes back', async () => {
    there = 'nobody';
    await client.reminders();
    there = 'home';
    await client.reminders();
    expect(pebbo.calls).toHaveLength(2);
    clock += 31_000;
    await client.reminders();
    expect(pebbo.calls).toHaveLength(3);
    await settle();
    expect(relay.standing).toHaveLength(0);
    await client.memories();
    expect(direct).toEqual(['GET /me', 'GET /me', 'GET /memories with token']);
    expect(way.state.place).toBe('home');
  });

  test('looks at once when someone comes back to the app', async () => {
    there = 'nobody';
    await client.reminders();
    there = 'home';
    way.unsure();
    await client.reminders();
    expect(direct).toEqual(['GET /me', 'GET /me', 'GET /reminders with token']);
  });

  test('is not mistaken for home because of an answer from before', async () => {
    there = 'home';
    let arrive = (_: Response) => {};
    const late = new Promise<Response>((resolve) => (arrive = resolve));
    slow = (known) => (known ? late : undefined);
    const before = client.reminders();
    await settle();
    slow = undefined;
    there = 'nobody';
    way.unsure();
    const chat = client.chat(myMessage('Hallo'));
    await vi.waitFor(() => expect(relay.opened).toHaveLength(1));
    arrive(Response.json(['late']));
    expect(await before).toEqual(['late']);
    expect(await chat).toEqual(['/api/app/chat']);
    expect(way.state.place).toBe('away');
    expect(relay.opened).toHaveLength(1);
  });

  test('is looked for anew if the phone moves while it looks', async () => {
    let arrive = (_: Response) => {};
    slow = () => new Promise<Response>((resolve) => (arrive = resolve));
    const asked = client.reminders();
    await settle();
    slow = undefined;
    there = 'nobody';
    way.unsure();
    arrive(Response.json({}, REFUSED));
    expect(await asked).toEqual(['/api/app/reminders']);
    expect(way.state.place).toBe('away');
  });

  test('finds the relay when home is lost in the middle, and repeats only what it reads', async () => {
    await client.reminders();
    there = 'nobody';
    expect(await client.reminders()).toEqual(['/api/app/reminders']);
    there = 'home';
    way.unsure();
    await client.reminders();
    await client.chat(myMessage('Hoi')); // Only the first one asks for the count before.
    there = 'nobody';
    expect(await code(client.chat(myMessage('Hoi')))).toBe('offline');
    expect(pebbo.calls).toEqual(['GET /reminders']);
    await client.chat(myMessage('Hoi'));
    expect(pebbo.calls).toEqual(['GET /reminders', 'POST /chat']);
  });

  test('is noticed when something else answers in the middle', async () => {
    await client.reminders();
    there = 'router';
    expect(await client.memories()).toEqual(['/api/app/memories']);
    expect(pebbo.calls).toEqual(['GET /memories']);
    expect(way.state.place).toBe('away');
  });

  test('is not taken for home because something else answers a message, which is sent only once', async () => {
    await client.chat(myMessage('Hoi'));
    there = 'router';
    expect(await code(client.chat(myMessage('Hallo')))).toBe('failed');
    expect(way.state.place).toBeUndefined();
    expect(relay.opened).toHaveLength(0);
  });

  test('a request that fails while Pebbo is there does not go over the relay', async () => {
    await client.reminders();
    breaks = true;
    expect(await code(client.reminders())).toBe('offline');
    expect(relay.opened).toHaveLength(0);
    expect(way.state).toEqual({ place: undefined, problem: undefined });
  });
});

describe('another Pebbo at the same address', () => {
  beforeEach(() => (there = 'stranger'));

  test('is told from the own one, which answers over the relay', async () => {
    expect(await client.reminders()).toEqual(['/api/app/reminders']);
    await client.chat(myMessage('Hoi'));
    clock += 31_000;
    await client.reminders();
    await settle();
    await client.reminders();
    // The token went there once, as without the relay, and not again.
    expect(direct.filter((call) => call.endsWith('with token'))).toHaveLength(1);
    expect(pebbo.calls).toEqual(['GET /reminders', 'GET /me', 'POST /chat', 'GET /reminders', 'GET /reminders']);
  });

  test('is forgotten when this network is left', async () => {
    await client.reminders();
    there = 'nobody';
    clock += 31_000;
    await client.reminders();
    await settle();
    there = 'home';
    clock += 31_000;
    await client.reminders();
    await settle();
    await client.reminders();
    expect(direct.at(-1)).toBe('GET /reminders with token');
  });

  test('looks like a refusal if nobody can tell', async () => {
    relay.reachable = false;
    expect(await code(client.reminders())).toBe('unpaired');
  });

  test('does not hide the end of the pairing', async () => {
    pebbo.admitted[0]!.token = 'another';
    expect(await code(client.reminders())).toBe('ended');
  });
});

describe('no weaker way', () => {
  test('a wrong Pebbo at the relay is an error, and nothing is tried instead', async () => {
    there = 'nobody';
    pebbo.forged = (offer) => offer.map((byte, at) => (at === 80 ? byte ^ 1 : byte));
    expect(await code(client.chat(myMessage('Geheimnis')))).toBe('relayUntrusted');
    expect(way.state).toEqual({ place: undefined, problem: 'relayUntrusted' });
    expect(direct).toEqual(['GET /me']);
    expect(relay.seen.join()).not.toContain('Geheimnis');
  });

  test('nobody anywhere is an error, and the next request looks for home first', async () => {
    there = 'nobody';
    relay.reachable = false;
    expect(await code(client.reminders())).toBe('relayDown');
    there = 'home';
    expect(await client.reminders()).toEqual(['/api/app/reminders']);
    expect(way.state).toEqual({ place: 'home', problem: undefined });
  });

  test('without the fingerprint from the QR code there is no relay', async () => {
    way.close();
    way = new Way({ address: ADDRESS, token: TOKEN }, pebbo.admit(TOKEN), {
      fetch: network,
      relay: { open: relay.open, random, now: () => clock },
    });
    there = 'nobody';
    await expect(way.fetch(`${ADDRESS}/api/app/me`, { method: 'GET' })).rejects.toThrow('Network request failed');
    expect(relay.opened).toHaveLength(0);
  });

  test('switched off, the connection ends at once', async () => {
    there = 'nobody';
    await client.reminders();
    way.use(undefined);
    expect(relay.standing).toHaveLength(0);
    expect(await code(client.reminders())).toBe('offline');
    expect(way.state).toEqual({ place: undefined, problem: undefined });
  });

  test('what exists only at home is not asked for from elsewhere', async () => {
    there = 'nobody';
    expect(await code(client.deleteRoutine({ id: 3, version: 'a' } as never))).toBe('onlyAtHome');
    expect(relay.opened).toHaveLength(0);
    expect(way.state.problem).toBeUndefined();
  });
});

test('unpairs over the relay', async () => {
  there = 'nobody';
  await client.unpair();
  expect(pebbo.calls).toEqual(['DELETE /me']);
});

test('gives up after its time, also while it looks for home', async () => {
  vi.useFakeTimers();
  const silent: Fetch = (_, init) =>
    new Promise((__, reject) => init?.signal?.addEventListener('abort', () => reject(new TypeError('Aborted'))));
  way.close();
  way = new Way({ address: ADDRESS, token: TOKEN, identity: pebbo.identity }, pebbo.admit(TOKEN), {
    fetch: silent,
    relay: { open: relay.open, random, now: () => clock },
  });
  const asked = createClient({ address: ADDRESS, token: TOKEN, fetch: way.fetch }).reminders();
  await vi.advanceTimersByTimeAsync(3_200);
  expect(await asked).toEqual(['/api/app/reminders']);
  vi.useRealTimers();
});

test.each([
  ['wss://relay.example.org', true],
  ['wss://relay.example.org:8443', true],
  ['wss://[2001:db8::1]', true],
  ['ws://127.0.0.1:9000', true],
  ['ws://relay.example.org', false],
  ['ws://192.168.1.5', false],
  ['https://relay.example.org', false],
  ['wss://relay.example.org/path', false],
  ['wss://relay.example.org?x=1', false],
  ['wss://user@relay.example.org', false],
  ['wss://relay', false],
  ['', false],
])('an address of a relay: %s', (address, usable) => {
  expect(readAccess({ address, route: 'abc', access: 'def' }) !== undefined).toBe(usable);
});

test.each([null, undefined, 'x', {}, { address: 'wss://relay.example.org', route: '', access: 'x' }])('no access: %j', (value) => {
  expect(readAccess(value)).toBeUndefined();
});
