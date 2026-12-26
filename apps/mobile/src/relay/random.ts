/**
 * Random bytes. Hermes has no `crypto.getRandomValues`, and `Math.random` can be guessed. The app
 * already contains one secure source: the random UUIDs of Expo's native part, which iOS and Android
 * draw from the system's own generator (`UUID()`, `UUID.randomUUID()`), each with 122 random bits.
 * Several of them go through SHA-256 for every 32 bytes. Without that source this throws, and the
 * relay cannot be used (decision 171).
 */
import { sha256 } from '@noble/hashes/sha2.js';
import { uuid } from 'expo';
import { joined, utf8 } from './bytes';
import type { Random } from './keys';

const BLOCK_BYTES = 32;
/** Three have 366 random bits, more than the 256 of a block. */
const UUIDS = 3;
const RANDOM_UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export function randomFrom(nextUuid: () => string): Random {
  const block = () => {
    const drawn = Array.from({ length: UUIDS }, nextUuid);
    if (!drawn.every((one) => RANDOM_UUID.test(one)) || new Set(drawn).size !== UUIDS) {
      throw new Error('This phone gives no random numbers');
    }
    return sha256(utf8(drawn.join()));
  };
  return (length) => joined(...Array.from({ length: Math.ceil(length / BLOCK_BYTES) }, block)).slice(0, length);
}

export const phoneRandom = randomFrom(() => uuid.v4());
