/**
 * The fixed examples of docs/relay.md against the bytes of relay.ts.
 *
 * To be sure that the examples are HPKE as RFC 9180 has it, and not only what one library makes of
 * it, they are opened here a second time, step by step with Web Crypto. That part is for this test
 * only: an app uses a library.
 */
import { describe, expect, test, vi } from 'vitest';
import known from '../vectors/relay-v1.json';
import {
  type Bytes,
  readRelayFrame,
  readRelayMessage,
  readRelayOffer,
  RELAY_LIMITS,
  RELAY_SUITE,
  RELAY_VERSION,
  type RelayPhoneMessage,
  type RelaySender,
  relayAnchorKey,
  relayFrame,
  relayHello,
  relayInfo,
  relaySigned,
  relayTranscript,
  writeRelayMessage,
} from './relay';

const { subtle } = globalThis.crypto;
const bytes = (hex: string): Bytes => Uint8Array.from(hex.match(/../g) ?? [], (pair) => parseInt(pair, 16));
const hex = (value: Uint8Array): string => Array.from(value, (byte) => byte.toString(16).padStart(2, '0')).join('');
const text = (value: string): Bytes => new TextEncoder().encode(value) as Bytes;
const sha256 = async (value: Bytes): Promise<Bytes> => new Uint8Array(await subtle.digest('SHA-256', value));
const cat = (...parts: Uint8Array[]): Bytes => Uint8Array.from(parts.flatMap((part) => [...part]));

const session = known.session;
const SECRET = known.messages[0]?.message.secret ?? '';

/** RFC 9180, sections 4, 4.1, 5.1 and 5.2, for the one suite and only for opening a single message. */
async function open(privateKey: string, publicKey: string, info: Bytes, enc: Bytes, ciphertext: Bytes): Promise<Bytes> {
  const hmac = async (key: Bytes, data: Bytes): Promise<Bytes> => {
    const used = await subtle.importKey('raw', key, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
    return new Uint8Array(await subtle.sign('HMAC', used, data));
  };
  const none = new Uint8Array(32); // HKDF without a salt.
  const extract = (suite: Bytes, salt: Bytes, label: string, input: Bytes) =>
    hmac(salt, cat(text('HPKE-v1'), suite, text(label), input));
  const expand = async (suite: Bytes, key: Bytes, label: string, input: Bytes, length: number) =>
    (await hmac(key, cat(Uint8Array.of(0, length), text('HPKE-v1'), suite, text(label), input, Uint8Array.of(1)))).slice(
      0,
      length,
    );
  const kem = cat(text('KEM'), Uint8Array.of(0, RELAY_SUITE.kem));
  const suite = cat(text('HPKE'), Uint8Array.of(0, RELAY_SUITE.kem, 0, RELAY_SUITE.kdf, 0, RELAY_SUITE.aead));

  const curve = { name: 'ECDH', namedCurve: 'P-256' };
  const url = (value: Uint8Array) =>
    btoa(String.fromCharCode(...value)).replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', '');
  const point = bytes(publicKey);
  const own = { kty: 'EC', crv: 'P-256', d: url(bytes(privateKey)), x: url(point.slice(1, 33)), y: url(point.slice(33)) };
  const mine = await subtle.importKey('jwk', own, curve, false, ['deriveBits']);
  const theirs = await subtle.importKey('raw', enc, curve, false, []);
  const dh = new Uint8Array(await subtle.deriveBits({ name: 'ECDH', public: theirs }, mine, 256));

  const shared = await expand(kem, await extract(kem, none, 'eae_prk', dh), 'shared_secret', cat(enc, point), 32);
  const context = cat(
    Uint8Array.of(0),
    await extract(suite, none, 'psk_id_hash', new Uint8Array()),
    await extract(suite, none, 'info_hash', info),
  );
  const secret = await extract(suite, shared, 'secret', new Uint8Array());
  const key = await subtle.importKey('raw', await expand(suite, secret, 'key', context, 32), 'AES-GCM', false, ['decrypt']);
  const iv = await expand(suite, secret, 'base_nonce', context, 12);
  return new Uint8Array(await subtle.decrypt({ name: 'AES-GCM', iv }, key, ciphertext));
}

function receive(from: string, number: number, frame: string): Promise<Bytes> {
  const parts = readRelayFrame(bytes(frame));
  if (!parts) return Promise.reject(new Error('no sealed frame'));
  const info = relayInfo(from as RelaySender, bytes(session.name), number);
  return from === 'phone'
    ? open(session.core_private, session.core_key, info, parts.enc, parts.ciphertext)
    : open(session.phone_private, session.phone_key, info, parts.enc, parts.ciphertext);
}

/** The checks of docs/relay.md, in their order. Gives the name of the session. */
async function accepted(frame: Bytes): Promise<string | undefined> {
  const offer = readRelayOffer(frame);
  if (!offer) return undefined;
  const fingerprint = await sha256(offer.anchor);
  if (hex(fingerprint) !== session.fingerprint) return undefined;
  const anchorKey = relayAnchorKey(offer.anchor);
  if (!anchorKey) return undefined;
  const { coreKey, validSeconds } = offer;
  const name = await sha256(relayTranscript({ fingerprint, phoneKey: bytes(session.phone_key), coreKey, validSeconds }));
  const key = await subtle.importKey('raw', anchorKey, { name: 'ECDSA', namedCurve: 'P-256' }, false, ['verify']);
  const check = { name: 'ECDSA', hash: 'SHA-256' };
  return (await subtle.verify(check, key, offer.signature, relaySigned(name))) ? hex(name) : undefined;
}

describe('the known session', () => {
  test('has the version, suite and limits of this file', () => {
    expect(known.version).toBe(RELAY_VERSION);
    expect(known.suite).toEqual(RELAY_SUITE);
    expect(known.limits).toEqual(RELAY_LIMITS);
  });

  test('has the known bytes', async () => {
    expect(hex(relayHello(bytes(session.phone_key)))).toBe(session.hello);
    const transcript = relayTranscript({
      fingerprint: bytes(session.fingerprint),
      phoneKey: bytes(session.phone_key),
      coreKey: bytes(session.core_key),
      validSeconds: session.valid_seconds,
    });
    expect(hex(transcript)).toBe(session.transcript);
    expect(hex(await sha256(transcript))).toBe(session.name);
    expect(hex(relaySigned(bytes(session.name)))).toBe(session.signed);
    expect(hex(relayAnchorKey(bytes(session.anchor)) ?? bytes(''))).toBe(session.anchor_key);
    expect(await accepted(bytes(session.offer))).toBe(session.name);
  });

  test.each(known.refused_offers)('refuses an offer: $why', async ({ offer }) => {
    expect(await accepted(bytes(offer))).toBeUndefined();
  });

  test('refuses an offer that is larger than a frame of the core may be', () => {
    const offer = bytes(session.offer);
    const filled = (length: number) => cat(offer, new Uint8Array(length - offer.length));
    expect(readRelayOffer(filled(RELAY_LIMITS.core_frame_bytes))).toBeDefined();
    expect(readRelayOffer(filled(RELAY_LIMITS.core_frame_bytes + 1))).toBeUndefined();
  });
});

describe('messages', () => {
  test.each(known.messages)('$from $number opens as RFC 9180 says', async ({ from, number, info, plaintext, frame }) => {
    expect(hex(relayInfo(from as RelaySender, bytes(session.name), number))).toBe(info);
    expect(hex(await receive(from, number, frame))).toBe(plaintext);
  });

  test('are written and read as known', () => {
    for (const { from, message, plaintext, frame } of known.messages) {
      expect(hex(relayFrame(bytes(frame).subarray(2)))).toBe(frame);
      if (from === 'phone') expect(hex(writeRelayMessage(message as RelayPhoneMessage))).toBe(plaintext);
      else expect(readRelayMessage(bytes(plaintext), SECRET)).toEqual(message);
    }
  });

  test.each(known.refused_frames)('refuses a frame for the $from: $why', async ({ from, number, frame }) => {
    const plaintext = await receive(from, number, frame).catch(() => undefined);
    // What the relay sealed itself opens, but does not know the secret.
    const read = plaintext && JSON.parse(new TextDecoder().decode(plaintext));
    if (plaintext) expect(read.secret).not.toBe(SECRET);
    if (plaintext && from === 'core') expect(readRelayMessage(plaintext, SECRET)).toBeUndefined();
  });

  test.each([
    'null',
    '[]',
    'no JSON',
    JSON.stringify({ type: 'opened' }),
    JSON.stringify({ type: 'opened', secret: '' }),
    JSON.stringify({ type: 'new', secret: SECRET }),
    JSON.stringify({ type: 'ended', secret: SECRET, reason: 'other' }),
    JSON.stringify({ type: 'answer', secret: SECRET, to: '1', status: 200, body: null }),
    JSON.stringify({ type: 'answer', secret: SECRET, to: 1, status: 200, body: {} }),
  ])('of the core are refused: %s', (message) => {
    expect(readRelayMessage(text(message), SECRET)).toBeUndefined();
    expect(readRelayMessage(text(message), '')).toBeUndefined();
  });

  test('are read without a TextDecoder, which not every phone has', () => {
    vi.stubGlobal('TextDecoder', undefined);
    try {
      const body = 'Grüezi, 7 °C und ein 🐦';
      const answer = { type: 'answer', secret: SECRET, to: 1, status: 200, body };
      expect(readRelayMessage(text(JSON.stringify(answer)), SECRET)).toEqual(answer);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  test.each([
    ['a lone continuation byte', '80'],
    ['a character that is cut off', 'c3'],
    ['a longer form than needed', 'c0af'],
    ['half of a pair', 'eda080'],
    ['a number beyond Unicode', 'f4908080'],
  ])('of the core are refused if they are not UTF-8: %s', (_, wrong) => {
    const [before, after] = JSON.stringify({ type: 'answer', secret: SECRET, to: 1, status: 200, body: '|' }).split('|');
    expect(readRelayMessage(cat(text(before ?? ''), text('x'), text(after ?? '')), SECRET)).toBeDefined();
    expect(readRelayMessage(cat(text(before ?? ''), bytes(wrong), text(after ?? '')), SECRET)).toBeUndefined();
  });

  test('stop at the limits', () => {
    const name = bytes(session.name);
    expect(relayInfo('phone', name, RELAY_LIMITS.messages - 1)).toHaveLength('Pebbo relay v1, phone'.length + 1 + 32 + 8);
    expect(() => relayInfo('phone', name, RELAY_LIMITS.messages)).toThrow(RangeError);
    expect(() => relayInfo('phone', name, 0.5)).toThrow(RangeError);
    const body = 'x'.repeat(RELAY_LIMITS.phone_frame_bytes);
    const request = { type: 'request', secret: SECRET, method: 'POST', path: '/api/app/chat', body } as const;
    expect(() => writeRelayMessage(request)).toThrow(RangeError);
  });
});

test('an anchor with no key or with two is refused', () => {
  const anchor = bytes(session.anchor);
  expect(relayAnchorKey(anchor.subarray(0, 60))).toBeUndefined();
  expect(relayAnchorKey(cat(anchor, anchor))).toBeUndefined();
});
