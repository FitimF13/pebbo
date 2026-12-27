/**
 * The protected connection between a paired phone and its own Pebbo over a relay, version 1.
 *
 * docs/relay.md describes it. This file holds the types, the limits and the exact bytes, and no
 * cryptography: hashing, checking the signature and HPKE come from libraries on both sides.
 * `vectors/relay-v1.json` holds fixed examples that the core and the app both check. The core's side
 * is core/src/pebbo/remote/session.py.
 */

export const RELAY_VERSION = 1;

/** RFC 9180: DHKEM(P-256, HKDF-SHA256), HKDF-SHA256, AES-256-GCM, base mode, one seal per message. */
export const RELAY_SUITE = { kem: 0x0010, kdf: 0x0001, aead: 0x0002 } as const;

export const RELAY_LIMITS = {
  /** How long a session takes requests, counted by each side from the offer with its own clock. */
  session_seconds: 600,
  /** Messages per direction and session. */
  messages: 1000,
  /** The largest frame a phone may send. */
  phone_frame_bytes: 65_536,
  /** The largest frame the core may send. */
  core_frame_bytes: 1_048_576,
  /** Messages are filled up with spaces to a multiple of this, so their length says less. */
  padding_bytes: 256,
} as const;

/**
 * What a phone gets from its Pebbo at home, never over the relay, to find it from elsewhere.
 * `GET /api/app/relay` answers with it, or with null while the owner has no relay switched on.
 */
export interface RelayAccess {
  /** Such as `wss://relay.example.org`, without a path. */
  address: string;
  /** Which instance the relay should pass frames to. A random name that says nothing about it. */
  route: string;
  /** Admits this phone at the relay, and nothing else. It is not the phone's token. */
  access: string;
}

/** The first frame of a phone's connection, as text. Everything after the relay's answer is binary. */
export interface RelayJoin {
  v: 1;
  route: string;
  access: string;
}

/** The relay's only text frame: the core is there, and the phone can send its hello. */
export interface RelayReady {
  v: 1;
  ready: true;
}

/**
 * Why the relay closed a phone's connection, as WebSocket close codes. They come from the relay, so
 * they are hints for a message on the screen. None of them says anything about the pairing.
 */
export const RELAY_CLOSED = {
  /** A frame that has no place here. */
  invalid: 4400,
  /** No such route, no such access, or the core is not connected. The relay does not say which. */
  unavailable: 4404,
  /** The core speaks another version of this protocol. */
  version: 4406,
  timeout: 4408,
  /** The session is over. The phone may connect again. */
  ended: 4410,
  too_large: 4413,
  /** Too many connections. */
  busy: 4429,
} as const;

// Messages: JSON inside the encryption ------------------------------------------------------------

/** The phone's first message. */
export interface RelayOpen {
  type: 'open';
  /** 32 random bytes as base64url, new for every session. Every later message of both sides repeats it. */
  secret: string;
  /** The phone's token, as in `Authorization: Bearer` at home. */
  token: string;
  /** The access of `RelayAccess` that belongs to this token. The relay sees it too, so it proves nothing alone. */
  access: string;
}

export interface RelayRequest {
  type: 'request';
  secret: string;
  method: 'GET' | 'POST' | 'PUT' | 'DELETE';
  /** Below `/api/app/`. */
  path: string;
  /** The JSON text of the body. */
  body: string | null;
}

export type RelayPhoneMessage = RelayOpen | RelayRequest;

/** The core accepted the token. */
export interface RelayOpened {
  type: 'opened';
  secret: string;
}

export interface RelayAnswer {
  type: 'answer';
  secret: string;
  /** The number of the phone's message that asked. Answers can arrive in another order than requests. */
  to: number;
  status: number;
  body: string | null;
}

/** Why the core ends a session. Only `unpaired` means that the pairing is over. */
export type RelayEnd = 'unpaired' | 'expired' | 'stopped';

export interface RelayEnded {
  type: 'ended';
  secret: string;
  reason: RelayEnd;
}

export type RelayCoreMessage = RelayOpened | RelayAnswer | RelayEnded;

// Bytes --------------------------------------------------------------------------------------------

export type Bytes = Uint8Array<ArrayBuffer>;
export type RelaySender = 'phone' | 'core';

const HELLO = 1;
const OFFER = 2;
const SEALED = 3;
/** An uncompressed point on P-256: 0x04, x, y. */
const KEY_BYTES = 65;
const SIGNATURE_BYTES = 64;
const HASH_BYTES = 32;
const OFFER_HEAD = 4 + KEY_BYTES + SIGNATURE_BYTES;
/** `enc` of the KEM and the tag of AES-GCM. */
const SEAL_BYTES = KEY_BYTES + 16;
// SubjectPublicKeyInfo of an uncompressed P-256 key up to the point itself (RFC 5480).
const KEY_PREFIX = [
  0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x02, 0x01, 0x06, 0x08, 0x2a, 0x86, 0x48, 0xce,
  0x3d, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00,
];

const utf8 = (text: string): Bytes => new TextEncoder().encode(text) as Bytes;

/**
 * The text of UTF-8 bytes. Throws for anything else. Not with `TextDecoder`, because the app's
 * JavaScript engine is not known to have one on every phone.
 */
function utf8Text(value: Uint8Array): string {
  let escaped = '';
  for (const byte of value) escaped += `%${byte < 16 ? '0' : ''}${byte.toString(16)}`;
  return decodeURIComponent(escaped);
}

function joined(...parts: (Uint8Array | number[])[]): Bytes {
  const all = new Uint8Array(parts.reduce((length, part) => length + part.length, 0));
  let at = 0;
  for (const part of parts) {
    all.set(part, at);
    at += part.length;
  }
  return all;
}

function sized(value: Uint8Array, bytes: number): Uint8Array {
  if (value.length !== bytes) throw new RangeError(`Expected ${bytes} bytes, got ${value.length}`);
  return value;
}

/** The phone's first binary frame. `phoneKey` belongs to this one connection. */
export function relayHello(phoneKey: Uint8Array): Bytes {
  return joined([RELAY_VERSION, HELLO], sized(phoneKey, KEY_BYTES));
}

export interface RelayOffer {
  validSeconds: number;
  /** The core's public key for this session. */
  coreKey: Bytes;
  /** ECDSA with P-256 and SHA-256 over `relaySigned`, as r and s with 32 bytes each. s may be high. */
  signature: Bytes;
  /** The anchor certificate as DER. Its SHA-256 has to be the fingerprint from the pairing. */
  anchor: Bytes;
}

/** Split the core's offer. Nothing in it is checked yet, see docs/relay.md for the order of checks. */
export function readRelayOffer(frame: Uint8Array): RelayOffer | undefined {
  if (frame.length > RELAY_LIMITS.core_frame_bytes) return undefined;
  if (frame.length <= OFFER_HEAD || frame[0] !== RELAY_VERSION || frame[1] !== OFFER) return undefined;
  const validSeconds = (frame[2] ?? 0) * 256 + (frame[3] ?? 0);
  if (validSeconds < 1 || validSeconds > RELAY_LIMITS.session_seconds) return undefined;
  const signatureAt = 4 + KEY_BYTES;
  return {
    validSeconds,
    coreKey: joined(frame.subarray(4, signatureAt)),
    signature: joined(frame.subarray(signatureAt, OFFER_HEAD)),
    anchor: joined(frame.subarray(OFFER_HEAD)),
  };
}

/**
 * The public key in an anchor certificate, as an uncompressed point. Only for a certificate whose
 * SHA-256 was compared with the fingerprint: then its bytes come from the owner's own Pebbo.
 */
export function relayAnchorKey(anchor: Uint8Array): Bytes | undefined {
  const starts: number[] = [];
  for (let at = 0; at + KEY_PREFIX.length + KEY_BYTES <= anchor.length; at += 1) {
    if (KEY_PREFIX.every((byte, index) => anchor[at + index] === byte)) starts.push(at + KEY_PREFIX.length);
  }
  const [start] = starts;
  return start !== undefined && starts.length === 1 ? joined(anchor.subarray(start, start + KEY_BYTES)) : undefined;
}

/** What both sides agreed on. Its SHA-256 names the session. */
export function relayTranscript(session: {
  fingerprint: Uint8Array;
  phoneKey: Uint8Array;
  coreKey: Uint8Array;
  validSeconds: number;
}): Bytes {
  return joined(
    [RELAY_VERSION],
    sized(session.fingerprint, HASH_BYTES),
    sized(session.phoneKey, KEY_BYTES),
    sized(session.coreKey, KEY_BYTES),
    [session.validSeconds >> 8, session.validSeconds & 255],
  );
}

/** What the anchor signs, in the form of TLS 1.3 (RFC 8446, section 4.4.3). */
export function relaySigned(session: Uint8Array): Bytes {
  return joined(new Uint8Array(64).fill(0x20), utf8('Pebbo relay v1, core offer'), [0], sized(session, HASH_BYTES));
}

/** `info` of HPKE: ties a message to its direction, its session and its place in it, counted from 0. */
export function relayInfo(from: RelaySender, session: Uint8Array, number: number): Bytes {
  if (!Number.isInteger(number) || number < 0 || number >= RELAY_LIMITS.messages) {
    throw new RangeError('No more messages in this session');
  }
  const counter = new Uint8Array(8);
  new DataView(counter.buffer).setUint32(4, number);
  return joined(utf8(`Pebbo relay v1, ${from}`), [0], sized(session, HASH_BYTES), counter);
}

/** `sealed` is `enc` followed by the ciphertext with its tag. */
export function relayFrame(sealed: Uint8Array): Bytes {
  return joined([RELAY_VERSION, SEALED], sealed);
}

/** `enc` and the ciphertext of a sealed frame from the core. */
export function readRelayFrame(frame: Uint8Array): { enc: Bytes; ciphertext: Bytes } | undefined {
  if (frame.length <= 2 + SEAL_BYTES || frame.length > RELAY_LIMITS.core_frame_bytes) return undefined;
  if (frame[0] !== RELAY_VERSION || frame[1] !== SEALED) return undefined;
  return { enc: joined(frame.subarray(2, 2 + KEY_BYTES)), ciphertext: joined(frame.subarray(2 + KEY_BYTES)) };
}

/** The plaintext of a message: JSON, filled up with spaces. */
export function writeRelayMessage(message: RelayPhoneMessage): Bytes {
  const text = utf8(JSON.stringify(message));
  const step = RELAY_LIMITS.padding_bytes;
  const padded = new Uint8Array(Math.ceil(text.length / step) * step).fill(0x20);
  if (2 + SEAL_BYTES + padded.length > RELAY_LIMITS.phone_frame_bytes) throw new RangeError('Message too large');
  padded.set(text);
  return padded;
}

/**
 * A decrypted message of the core, or `undefined` if it is none or does not repeat the secret. HPKE
 * alone does not say who sealed a message, so without the secret it can come from the relay.
 */
export function readRelayMessage(plaintext: Uint8Array, secret: string): RelayCoreMessage | undefined {
  let message: Partial<Record<string, unknown>> | null;
  try {
    message = JSON.parse(utf8Text(plaintext)) as typeof message;
  } catch {
    return undefined;
  }
  if (typeof message !== 'object' || message === null || !secret || message.secret !== secret) return undefined;
  switch (message.type) {
    case 'opened':
      return { type: 'opened', secret };
    case 'answer': {
      const { to, status, body } = message;
      if (typeof to !== 'number' || typeof status !== 'number') return undefined;
      return body === null || typeof body === 'string' ? { type: 'answer', secret, to, status, body } : undefined;
    }
    case 'ended': {
      const { reason } = message;
      if (reason !== 'unpaired' && reason !== 'expired' && reason !== 'stopped') return undefined;
      return { type: 'ended', secret, reason };
    }
    default:
      return undefined;
  }
}
