import type { RelayAccess } from '@pebbo/contracts';

// As the core stores it (pebbo.remote.storage): scheme, a full host name or an IP address, and a port.
// Without TLS only on this computer itself, for tests.
const ADDRESS = /^(wss:\/\/([a-z0-9-]+(\.[a-z0-9-]+)+|\[[0-9a-f:]+\])|ws:\/\/(127\.0\.0\.1|\[::1\]))(:[1-9]\d{0,4})?$/;
const WORD = /^[A-Za-z0-9_-]{1,100}$/;

/** What a Pebbo or the storage gave as the access to a relay, or `undefined` if it is none that can be used. */
export function readAccess(value: unknown): RelayAccess | undefined {
  if (typeof value !== 'object' || value === null) return undefined;
  const { address, route, access } = value as Partial<Record<string, unknown>>;
  if (typeof address !== 'string' || !ADDRESS.test(address)) return undefined;
  if (typeof route !== 'string' || !WORD.test(route) || typeof access !== 'string' || !WORD.test(access)) return undefined;
  return { address, route, access };
}

export const sameAccess = (one: RelayAccess, other: RelayAccess) =>
  one.address === other.address && one.route === other.route && one.access === other.access;
