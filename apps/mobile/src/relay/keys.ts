/** P-256 keys, from @noble/curves. */
import { p256 } from '@noble/curves/nist.js';

/** Bytes that nobody can guess. Always passed in, so no library looks for a source of its own. */
export type Random = (length: number) => Uint8Array;

/** An uncompressed point: 0x04, x, y. */
export const POINT_BYTES = 65;

/** More than a key has, so that no key is more likely than another (FIPS 186-5, A.2.1). */
const SEED_BYTES = 48;

export const newKey = (random: Random): Uint8Array => p256.utils.randomSecretKey(random(SEED_BYTES));

export const publicKeyOf = (key: Uint8Array): Uint8Array => p256.getPublicKey(key, false);

/** The x coordinate both sides get. Throws for anything that is not an uncompressed point on the curve. */
export function sharedPoint(key: Uint8Array, point: Uint8Array): Uint8Array {
  if (point.length !== POINT_BYTES) throw new RangeError('Not an uncompressed point');
  return p256.getSharedSecret(key, point, false).slice(1, 33);
}

/** ECDSA with SHA-256. `signature` is r and s with 32 bytes each, and s may be high, as OpenSSL signs. */
export function isSigned(signature: Uint8Array, message: Uint8Array, point: Uint8Array): boolean {
  try {
    return p256.verify(signature, message, point, { lowS: false, format: 'compact' });
  } catch {
    return false;
  }
}
