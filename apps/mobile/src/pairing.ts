/**
 * Pairing this phone with a Pebbo: from the QR code's link or a typed address and code to
 * stored credentials. The token is kept in the platform's secure storage (see storage.ts).
 */
import { isPairingCode, localAddress, type PairingTarget, type PersonInfo } from '@pebbo/contracts';
import { pair, type Fetch } from './api/client';
import { AppError, errorCode } from './errors';
import type { ValueStore } from './storage';

export interface Credentials {
  address: string;
  token: string;
  phoneId: number;
  phoneName: string;
  person: PersonInfo;
}

export interface PairingInput {
  address: string;
  code: string;
  name: string;
}

/** Whether an attempt used the address and code of this QR code, also if the address was typed in a shorter way. */
export function isAttemptWith(target: PairingTarget, { address, code }: PairingTarget): boolean {
  if (code !== target.code) return false;
  try {
    return localAddress(address) === target.address;
  } catch {
    return false;
  }
}

/** Pair with the core and store the credentials. `errorCode` tells what went wrong. */
export async function pairPhone(
  input: PairingInput,
  deps: { fetch: Fetch; store: ValueStore },
): Promise<Credentials> {
  const address = localAddress(input.address);
  const code = input.code.replace(/\D/g, '');
  if (!isPairingCode(code)) throw new AppError('codeFormat');
  const name = input.name.trim().slice(0, 40);
  const reply = await pair(deps.fetch, address, code, name);
  const credentials: Credentials = {
    address,
    token: reply.token,
    phoneId: reply.phone.id,
    phoneName: reply.phone.name,
    person: reply.person,
  };
  try {
    await deps.store.save(JSON.stringify(credentials));
  } catch {
    throw new AppError('storage');
  }
  return credentials;
}

function parseCredentials(raw: string | null): Credentials | undefined {
  if (!raw) return undefined;
  try {
    const value = JSON.parse(raw) as Partial<Credentials>;
    if (
      typeof value.address === 'string' &&
      typeof value.token === 'string' &&
      typeof value.phoneId === 'number' &&
      typeof value.phoneName === 'string' &&
      typeof value.person?.name === 'string'
    ) {
      // Throws, like unreadable credentials, if the address is not on the local network.
      return { ...(value as Credentials), address: localAddress(value.address) };
    }
  } catch {
    // Unusable credentials are treated as not paired.
  }
  return undefined;
}

/** The stored credentials, or `undefined` if this phone is not paired. */
export async function loadCredentials(store: ValueStore): Promise<Credentials | undefined> {
  const raw = await store.load();
  const credentials = parseCredentials(raw);
  if (raw && !credentials) await store.clear();
  return credentials;
}

/** Delete the stored credentials of one pairing. Those of a newer pairing stay. */
export async function forgetCredentials(store: ValueStore, token: string): Promise<void> {
  // What cannot be read cannot be used either, so it is deleted.
  const stored = parseCredentials(await store.load().catch(() => null));
  if (stored && stored.token !== token) return;
  await store.clear();
}

/**
 * Unpair: tell the core if it is reachable, and forget the token in any case. Returns whether the
 * core knows. If not, the person has to remove the phone in the control centre as well.
 */
export async function unpairPhone(unpair: () => Promise<void>, store: ValueStore, token: string): Promise<boolean> {
  let told = true;
  try {
    await unpair();
  } catch (error) {
    // "unpaired" means the core removed this phone already.
    told = errorCode(error) === 'unpaired';
  }
  await forgetCredentials(store, token);
  return told;
}
