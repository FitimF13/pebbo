/**
 * Pairing this phone with a Pebbo: from the QR code's link or a typed address and code to
 * stored credentials. The token is kept in the platform's secure storage (see storage.ts).
 */
import { isPairingCode, localAddress, type PairingTarget, type PersonInfo, type RelayAccess } from '@pebbo/contracts';
import { createClient, pair, type Fetch } from './api/client';
import { AppError, errorCode } from './errors';
import { readAccess } from './relay/access';
import type { ValueStore } from './storage';

export interface Credentials {
  address: string;
  token: string;
  phoneId: number;
  phoneName: string;
  person: PersonInfo;
  /** What the owner called this Pebbo. Missing if its core does not say. */
  instance?: string;
  /**
   * SHA-256 of the Pebbo's identity from the QR code, by which the phone recognises it away from home.
   * Missing if the address was typed.
   */
  identity?: string;
  /** The way over the relay the person agreed to. Missing while it is off, which it is at first. */
  relay?: RelayAccess | undefined;
}

export interface PairingInput {
  address: string;
  code: string;
  name: string;
  /** Only if address and code are those of the QR code it was in. */
  identity?: string | undefined;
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
    ...(input.identity && { identity: input.identity }),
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

/** Store a change of the credentials, for as long as the pairing is stored. */
export async function rememberChange(store: ValueStore, known: Credentials, next: Credentials): Promise<Credentials> {
  if (next !== known && parseCredentials(await store.load())?.token === next.token) {
    await store.save(JSON.stringify(next));
  }
  return next;
}

/** Keep the name the core gives itself. */
export async function rememberName(store: ValueStore, credentials: Credentials, instance: unknown): Promise<Credentials> {
  return rememberChange(store, credentials, named(credentials, instance));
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
      const { identity, relay, ...rest } = value as Credentials;
      const access = readAccess(relay);
      return {
        ...rest,
        // Throws, like unreadable credentials, if the address is not on the local network.
        address: localAddress(value.address),
        ...(typeof identity === 'string' && { identity }),
        ...(access && { relay: access }),
      };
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
 * core confirmed it. If not, the phone may still be listed in the control centre.
 */
export async function unpairPhone(unpair: () => Promise<void>, store: ValueStore, token: string): Promise<boolean> {
  // A refusal is no confirmation: another Pebbo with the same address may have answered.
  const told = await unpair().then(
    () => true,
    () => false,
  );
  await forgetCredentials(store, token);
  return told;
}
