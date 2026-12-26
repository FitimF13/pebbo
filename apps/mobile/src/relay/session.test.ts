/** The phone's side of a session against the fixed examples of docs/relay.md. */
import { describe, expect, test, vi } from 'vitest';
import { RELAY_LIMITS, readRelayFrame, relayInfo } from '@pebbo/contracts';
import known from '@pebbo/contracts/vectors/relay-v1.json';
import { hex, unhex } from './bytes';
import { open } from './hpke';
import { newKey } from './keys';
import { PhoneSession, SessionBroken, UntrustedOffer } from './session';

vi.mock('./keys', async (original) => {
  const keys = await original<typeof import('./keys')>();
  return { ...keys, newKey: vi.fn(keys.newKey) };
});

const { session, messages } = known;
const opening = messages[0]!.message as { secret: string; token: string; access: string };
const random = (length: number) => globalThis.crypto.getRandomValues(new Uint8Array(length));
const start = (fingerprint = session.fingerprint) =>
  new PhoneSession(fingerprint, random, { key: unhex(session.phone_private), secret: opening.secret });
const accepted = () => {
  const phone = start();
  phone.accept(unhex(session.offer));
  return phone;
};
/** What the core reads in a frame of the phone. */
const read = (frame: Uint8Array, number: number) => {
  const parts = readRelayFrame(frame)!;
  const plain = open(unhex(session.core_private), relayInfo('phone', unhex(session.name), number), parts.enc, parts.ciphertext);
  expect(plain.length % RELAY_LIMITS.padding_bytes).toBe(0);
  return JSON.parse(new TextDecoder().decode(plain)) as object;
};

test('says hello and takes the offer of its own Pebbo', () => {
  const phone = start();
  expect(hex(phone.hello)).toBe(session.hello);
  expect(phone.accept(unhex(session.offer))).toBe(session.valid_seconds);
});

test.each(known.refused_offers)('refuses an offer: $why', ({ offer }) => {
  const phone = start();
  expect(() => phone.accept(unhex(offer))).toThrow(UntrustedOffer);
  // Nothing can be sealed after that, not even with the right offer.
  expect(() => phone.open(opening.token, opening.access)).toThrow(SessionBroken);
  expect(() => phone.accept(unhex(session.offer))).toThrow(SessionBroken);
});

test('refuses its own offer if the pairing names another fingerprint', () => {
  const other = `${session.fingerprint.slice(0, -1)}${session.fingerprint.endsWith('0') ? '1' : '0'}`;
  expect(() => start(other).accept(unhex(session.offer))).toThrow(UntrustedOffer);
});

test('seals nothing before the offer was checked', () => {
  expect(() => start().open(opening.token, opening.access)).toThrow(SessionBroken);
  expect(() => start().request('GET', '/api/app/me', null)).toThrow(SessionBroken);
});

test('keeps no key of a message', () => {
  const phone = accepted();
  vi.mocked(newKey).mockClear();
  phone.open(opening.token, opening.access);
  const [key] = vi.mocked(newKey).mock.results;
  expect(key?.value).toEqual(new Uint8Array(32));
});

test('sends what the core understands, with the secret and its own count', () => {
  const phone = accepted();
  expect(read(phone.open(opening.token, opening.access), 0)).toEqual(messages[0]!.message);
  const first = phone.request('GET', '/api/app/reminders', null);
  const second = phone.request('POST', '/api/app/chat', '{"text":"Hoi"}');
  expect([first.number, second.number]).toEqual([1, 2]);
  const secret = opening.secret;
  expect(read(first.frame, 1)).toEqual({ type: 'request', secret, method: 'GET', path: '/api/app/reminders', body: null });
  expect(read(second.frame, 2)).toEqual({ type: 'request', secret, method: 'POST', path: '/api/app/chat', body: '{"text":"Hoi"}' });
});

describe('the messages of the core', () => {
  const fromCore = messages.filter(({ from }) => from === 'core');

  test('are read in their order', () => {
    const phone = accepted();
    for (const { message, frame } of fromCore) expect(phone.read(unhex(frame))).toEqual(message);
  });

  test('do not open in another order, and nothing opens after that', () => {
    const phone = accepted();
    expect(() => phone.read(unhex(fromCore[1]!.frame))).toThrow(SessionBroken);
    expect(() => phone.read(unhex(fromCore[0]!.frame))).toThrow(SessionBroken);
    expect(() => phone.request('GET', '/api/app/me', null)).toThrow(SessionBroken);
  });

  test.each(known.refused_frames.filter(({ from }) => from === 'core'))('are refused: $why', ({ number, frame }) => {
    const phone = accepted();
    for (const { frame: earlier } of fromCore.slice(0, number)) phone.read(unhex(earlier));
    expect(() => phone.read(unhex(frame))).toThrow(SessionBroken);
  });
});

test('ends with its last message, and with close', () => {
  const phone = accepted();
  for (let number = 0; number < RELAY_LIMITS.messages; number += 1) {
    expect(phone.left).toBe(RELAY_LIMITS.messages - number);
    phone.request('GET', '/api/app/me', null);
  }
  expect(phone.left).toBe(0);
  expect(() => phone.request('GET', '/api/app/me', null)).toThrow(SessionBroken);
  const closed = accepted();
  closed.close();
  expect(() => closed.request('GET', '/api/app/me', null)).toThrow(SessionBroken);
});

test('a message that is too large is refused before anything is sealed, and the session goes on', () => {
  const phone = accepted();
  phone.open(opening.token, opening.access);
  expect(() => phone.request('POST', '/api/app/chat', 'x'.repeat(RELAY_LIMITS.phone_frame_bytes))).toThrow(RangeError);
  expect(phone.request('GET', '/api/app/me', null).number).toBe(1);
});

test('two sessions share no key and no secret', () => {
  const [one, other] = [new PhoneSession(session.fingerprint, random), new PhoneSession(session.fingerprint, random)];
  expect(hex(one.hello)).not.toBe(hex(other.hello));
});
