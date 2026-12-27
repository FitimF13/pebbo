/**
 * One message for one receiver: HPKE (RFC 9180) in base mode with DHKEM(P-256, HKDF-SHA256),
 * HKDF-SHA256 and AES-GCM, as a single call for each message (section 6.1). The names are those of
 * the RFC.
 *
 * Only the steps of the RFC are written here. The curve, the hash and the cipher come from
 * @noble/curves, @noble/hashes and @noble/ciphers, because Hermes has no Web Crypto (decision 171).
 */
import { gcm } from '@noble/ciphers/aes.js';
import { expand, extract } from '@noble/hashes/hkdf.js';
import { sha256 } from '@noble/hashes/sha2.js';
import { RELAY_SUITE } from '@pebbo/contracts';
import { joined, utf8 } from './bytes';
import { publicKeyOf, sharedPoint } from './keys';

interface Aead {
  id: number;
  /** Nk */
  keyBytes: number;
}

export const AES_256_GCM: Aead = { id: RELAY_SUITE.aead, keyBytes: 32 };
/** Only for the example in RFC 9180. */
export const AES_128_GCM: Aead = { id: 0x0001, keyBytes: 16 };

const NONCE_BYTES = 12;
const NONE = new Uint8Array();
const MODE_BASE = Uint8Array.of(0);
const VERSION = utf8('HPKE-v1');

const twoBytes = (value: number) => Uint8Array.of(value >> 8, value & 255);
const KEM_SUITE = joined(utf8('KEM'), twoBytes(RELAY_SUITE.kem));

const labeledExtract = (suite: Uint8Array, salt: Uint8Array, label: string, ikm: Uint8Array) =>
  extract(sha256, joined(VERSION, suite, utf8(label), ikm), salt);
const labeledExpand = (suite: Uint8Array, prk: Uint8Array, label: string, info: Uint8Array, length: number) =>
  expand(sha256, prk, joined(twoBytes(length), VERSION, suite, utf8(label), info), length);

/** ExtractAndExpand of section 4.1. */
function sharedSecret(dh: Uint8Array, enc: Uint8Array, receiver: Uint8Array): Uint8Array {
  return labeledExpand(KEM_SUITE, labeledExtract(KEM_SUITE, NONE, 'eae_prk', dh), 'shared_secret', joined(enc, receiver), 32);
}

/** KeySchedule of section 5.1, for the only message under this key. */
function cipher(shared: Uint8Array, info: Uint8Array, aad: Uint8Array, aead: Aead) {
  const suite = joined(utf8('HPKE'), twoBytes(RELAY_SUITE.kem), twoBytes(RELAY_SUITE.kdf), twoBytes(aead.id));
  const context = joined(
    MODE_BASE,
    labeledExtract(suite, NONE, 'psk_id_hash', NONE),
    labeledExtract(suite, NONE, 'info_hash', info),
  );
  const secret = labeledExtract(suite, shared, 'secret', NONE);
  return gcm(
    labeledExpand(suite, secret, 'key', context, aead.keyBytes),
    labeledExpand(suite, secret, 'base_nonce', context, NONCE_BYTES),
    aad,
  );
}

/** `enc` followed by the ciphertext. `key` is a new private key for this one message. */
export function seal(
  receiver: Uint8Array,
  info: Uint8Array,
  plaintext: Uint8Array,
  key: Uint8Array,
  aad: Uint8Array = NONE,
  aead: Aead = AES_256_GCM,
): Uint8Array {
  const enc = publicKeyOf(key);
  const shared = sharedSecret(sharedPoint(key, receiver), enc, receiver);
  return joined(enc, cipher(shared, info, aad, aead).encrypt(plaintext));
}

/** Throws if anything about the message does not fit. */
export function open(
  key: Uint8Array,
  info: Uint8Array,
  enc: Uint8Array,
  ciphertext: Uint8Array,
  aad: Uint8Array = NONE,
  aead: Aead = AES_256_GCM,
): Uint8Array {
  const shared = sharedSecret(sharedPoint(key, enc), enc, publicKeyOf(key));
  return cipher(shared, info, aad, aead).decrypt(ciphertext);
}
