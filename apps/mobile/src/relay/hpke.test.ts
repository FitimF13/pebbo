/** The seals of the app against RFC 9180 and against the fixed examples of docs/relay.md. */
import { describe, expect, test } from 'vitest';
import { readRelayFrame, relayInfo, type RelaySender } from '@pebbo/contracts';
import known from '@pebbo/contracts/vectors/relay-v1.json';
import { hex, unhex } from './bytes';
import { AES_128_GCM, AES_256_GCM, open, seal } from './hpke';
import { newKey, publicKeyOf } from './keys';

const text = (value: string) => new TextEncoder().encode(value);

/** RFC 9180, appendix A.3.1: DHKEM(P-256, HKDF-SHA256), HKDF-SHA256, AES-128-GCM, base mode. */
const RFC = {
  info: '4f6465206f6e2061204772656369616e2055726e',
  skEm: '4995788ef4b9d6132b249ce59a77281493eb39af373d236a1fe415cb0c2d7beb',
  skRm: 'f3ce7fdae57e1a310d87f1ebbde6f328be0a99cdbcadf4d6589cf29de4b8ffd2',
  pkRm: '04fe8c19ce0905191ebc298a9245792531f26f0cece2460639e8bc39cb7f706a826a779b4cf969b8a0e539c7f62fb3d30ad6aa8f80e30f1d128aafd68a2ce72ea0',
  enc: '04a92719c6195d5085104f469a8b9814d5838ff72b60501e2c4466e5e67b325ac98536d7b61a1af4b78e5b7f951c0900be863c403ce65c9bfcb9382657222d18c4',
  aad: '436f756e742d30',
  pt: '4265617574792069732074727574682c20747275746820626561757479',
  ct: '5ad590bb8baa577f8619db35a36311226a896e7342a6d836d8b7bcd2f20b6c7f9076ac232e3ab2523f39513434',
};

describe('the example of RFC 9180, A.3.1', () => {
  test('is sealed to the same bytes', () => {
    const sealed = seal(unhex(RFC.pkRm), unhex(RFC.info), unhex(RFC.pt), unhex(RFC.skEm), unhex(RFC.aad), AES_128_GCM);
    expect(hex(sealed)).toBe(RFC.enc + RFC.ct);
  });

  test('opens', () => {
    const opened = open(unhex(RFC.skRm), unhex(RFC.info), unhex(RFC.enc), unhex(RFC.ct), unhex(RFC.aad), AES_128_GCM);
    expect(hex(opened)).toBe(RFC.pt);
  });

  test('does not open as another suite, with another info or with other data', () => {
    const [key, info, enc, ct, aad] = [RFC.skRm, RFC.info, RFC.enc, RFC.ct, RFC.aad].map(unhex) as [
      Uint8Array,
      Uint8Array,
      Uint8Array,
      Uint8Array,
      Uint8Array,
    ];
    expect(() => open(key, info, enc, ct, aad, AES_256_GCM)).toThrow();
    expect(() => open(key, text('other'), enc, ct, aad, AES_128_GCM)).toThrow();
    expect(() => open(key, info, enc, ct, text('other'), AES_128_GCM)).toThrow();
    expect(() => open(key, info, enc, ct.map((byte, at) => (at === 3 ? byte ^ 1 : byte)), aad, AES_128_GCM)).toThrow();
  });
});

describe('the fixed examples of the relay', () => {
  const { session } = known;
  const receive = (from: string, number: number, frame: string) => {
    const parts = readRelayFrame(unhex(frame));
    if (!parts) throw new Error('no sealed frame');
    const info = relayInfo(from as RelaySender, unhex(session.name), number);
    return open(unhex(from === 'phone' ? session.core_private : session.phone_private), info, parts.enc, parts.ciphertext);
  };

  test('have the public keys of their private keys', () => {
    expect(hex(publicKeyOf(unhex(session.phone_private)))).toBe(session.phone_key);
    expect(hex(publicKeyOf(unhex(session.core_private)))).toBe(session.core_key);
  });

  test.each(known.messages)('$from $number opens', ({ from, number, plaintext, frame }) => {
    expect(hex(receive(from, number, frame))).toBe(plaintext);
  });
});

test('what is sealed opens only for its receiver, and every seal has a key of its own', () => {
  const [mine, other] = [newKey(random), newKey(random)];
  const sealed = [1, 2].map(() => seal(publicKeyOf(mine), text('info'), text('hello'), newKey(random)));
  expect(hex(sealed[0]!)).not.toBe(hex(sealed[1]!));
  for (const one of sealed) {
    const [enc, ciphertext] = [one.slice(0, 65), one.slice(65)];
    expect(open(mine, text('info'), enc, ciphertext)).toEqual(text('hello'));
    expect(() => open(other, text('info'), enc, ciphertext)).toThrow();
  }
});

test('a key that is no point on the curve, or in another form, is refused', () => {
  const key = newKey(random);
  const point = publicKeyOf(key);
  const off = point.map((byte, at) => (at === 64 ? byte ^ 1 : byte));
  const compressed = Uint8Array.of(2 + (point[64]! & 1), ...point.slice(1, 33));
  for (const wrong of [off, compressed, new Uint8Array(65), new Uint8Array(1)]) {
    expect(() => seal(wrong, text('info'), text('hello'), key)).toThrow();
    expect(() => open(key, text('info'), wrong, new Uint8Array(40))).toThrow();
  }
});

function random(length: number): Uint8Array {
  return globalThis.crypto.getRandomValues(new Uint8Array(length));
}
