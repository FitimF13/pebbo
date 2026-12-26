/**
 * Pairing this phone with a Pebbo: from the QR code's link or a typed address and code to
 * stored credentials. The token is kept in the platform's secure storage (see storage.ts).
 */
import { isPairingCode, localAddress, type PairingTarget, type PersonInfo } from '@pebbo/contracts';
import { createClient, pair, type Fetch } from './api/client';
import { AppError, errorCode } from './errors';
import type { ValueStore } from './storage';

export interface Credentials {
  address: string;
  token: string;
  phoneId: number;
  phoneName: string;
  person: PersonInfo;
  /** What the owner called this Pebbo. Missing if its core does not say. */
  instance?: string;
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

interface Deps {
  fetch: Fetch;
  store: ValueStore;
}

/**
 * The phone has its access, but does not know whether the core counts it as paired. `confirmPairing`
 * finds out. The access stays stored meanwhile, so nothing is lost if the app is closed.
 */
export class UnconfirmedPairing extends AppError {
  constructor(
    readonly credentials: Credentials,
    /** The code that was used, to recognise another attempt with it. */
    readonly target: PairingTarget,
  ) {
    super('pairingUnconfirmed');
    this.name = 'UnconfirmedPairing';
  }
}

/**
 * Pair with the core, store the credentials and confirm to the core that they arrived. A core drops
 * a pairing that is not confirmed, so a lost answer leaves nothing behind. `errorCode` tells what
 * went wrong. The phone is not paired then, unless it is an `UnconfirmedPairing`.
 */
export async function pairPhone(input: PairingInput, deps: Deps): Promise<Credentials> {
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
  return confirmPairing(new UnconfirmedPairing(credentials, { address, code }), deps);
}

/** The credentials with the name the core gives itself, or as they are if it gives none. */
function named(credentials: Credentials, instance: unknown): Credentials {
  const name = typeof instance === 'string' ? instance.trim().slice(0, 40) : '';
  return name && name !== credentials.instance ? { ...credentials, instance: name } : credentials;
}

/** Keep the name the core gives itself, for as long as the pairing is stored. */
export async function rememberName(store: ValueStore, credentials: Credentials, instance: unknown): Promise<Credentials> {
  const next = named(credentials, instance);
  if (next !== credentials && parseCredentials(await store.load())?.token === next.token) {
    await store.save(JSON.stringify(next));
  }
  return next;
}

/** Ask the core whether the pairing stands. The first such request also completes it. */
export async function confirmPairing(pairing: UnconfirmedPairing, { fetch, store }: Deps): Promise<Credentials> {
  const { credentials } = pairing;
  let instance: unknown;
  try {
    instance = (await createClient({ ...credentials, fetch }).me()).instance;
  } catch (error) {
    if (errorCode(error) !== 'unpaired') throw pairing;
    // Worthless now. If it cannot be deleted, the core refuses it all the same.
    await forgetCredentials(store, credentials.token).catch(() => undefined);
    throw new AppError('pairingEnded');
  }
  // Without its name the pairing is just as good, and the settings ask for it again.
  return rememberName(store, credentials, instance).catch(() => credentials);
}

/** Give up an unconfirmed pairing, for another code. */
export async function dropPairing({ credentials }: UnconfirmedPairing, { fetch, store }: Deps): Promise<void> {
  await unpairPhone(createClient({ ...credentials, fetch }).unpair, store, credentials.token).catch(() => undefined);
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
