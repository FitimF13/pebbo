/**
 * The phone app API of the core (`/api/app/`, see core/src/pebbo/phones.py) and the
 * pairing link in the QR code, shared by the control centre and the phone app.
 */

export type Role = 'owner' | 'adult' | 'child' | 'colleague';

export interface PersonInfo {
  id: number;
  name: string;
  role: Role;
}

export interface PhoneInfo {
  id: number;
  name: string;
}

/**
 * `POST /api/app/pair`: the phone exchanges the code once for its own token. The pairing stands from
 * the first request with that token. Without one, the core drops it after two minutes.
 */
export interface PairRequest {
  code: string;
  name: string;
}

export interface PairResponse {
  token: string;
  phone: PhoneInfo;
  person: PersonInfo;
}

/** `GET /api/app/me` */
export interface MeResponse {
  person: PersonInfo;
  phone: PhoneInfo;
  version: string;
  /** What the owner called this Pebbo. A core from before decision 170 does not say. */
  instance?: string;
  /**
   * How many chat messages with a `message_id` this phone has sent. The core carries out each of them at
   * most once. A core from before decision 200 does not say, and takes every message for a new one.
   */
  chat_count?: number;
}

export interface AppReminder {
  id: number;
  person_id: number;
  text: string;
  due_at: number;
  due_text: string;
}

export interface AppMemory {
  id: number;
  /** Names exactly what is shown here. A change sends it back. A core from before decision 182 does not say. */
  version?: string;
  person_id: number | null;
  kind: 'fact' | 'preference' | 'summary';
  text: string;
  source: string;
  created_at: number;
}

/** `PUT /api/app/memories/{id}`: change a fact as it was shown. Any other version gets 409. */
export interface MemoryChange {
  text: string;
  version: string;
}

/** `POST /api/app/chat` */
export interface ChatRequest {
  text: string;
  /**
   * Made up at random for each message and kept when it is sent again. The core carries out one id at
   * most once per phone, and gives its answer again.
   */
  message_id?: string;
  /**
   * Only if nobody knows what became of an earlier attempt: the `chat_count` this phone knew before the
   * first one. If the core cannot tell either, it answers 409 and does nothing.
   */
  repeated_after?: number;
}

export interface ChatResponse {
  answer: string;
  emotion: string;
  /** What Pebbo did, as short sentences, for example "Hab ich mir gemerkt: Mag Tee." */
  actions: string[];
  /** As in `MeResponse`, with this message. */
  chat_count?: number;
}

/** `GET /api/app/notifications`: due reminders the phone has not acknowledged yet. */
export interface AppNotification {
  id: number;
  kind: 'reminder';
  text: string;
  due_at: number;
  due_text: string;
}

/** Control centre: `POST /api/control/phones/pairings` */
export interface NewPhonePairing extends PhonePairing {
  code: string;
  addresses: string[];
  reachable: boolean;
  /** SHA-256 of the instance's identity for the QR code, or null if it has none that can be used. */
  identity: string | null;
}

/** A code that can still be used. */
export interface PhonePairing {
  /** Never given to another code. */
  id: number;
  person_id: number;
  /** How long the code is still valid, by the core's own measure and not by a clock someone can set. */
  seconds_left: number;
}

/**
 * Why a code is over. `restarted`: the core was restarted. `unfinished`: a phone used the code, but
 * never confirmed that it got its access, so it is not paired.
 */
export type PairingEnd = 'used' | 'expired' | 'replaced' | 'locked' | 'cancelled' | 'restarted' | 'unfinished';

export interface EndedPhonePairing {
  id: number;
  person_id: number;
  reason: PairingEnd;
}

export interface PairedPhone {
  id: number;
  person_id: number;
  name: string;
  created_at: number;
  /** `null` until the phone confirmed its pairing with a first request. */
  last_seen_at: number | null;
}

/** Control centre: `GET /api/control/phones` */
export interface PhonesResponse {
  phones: PairedPhone[];
  pairings: PhonePairing[];
  /** The codes that ended in the last minutes, the latest one last: each person's newest code, and replaced ones. */
  ended: EndedPhonePairing[];
}

export const DEFAULT_PORT = 8100;
export const PAIRING_SCHEME = 'pebbo:';
const CODE = /^\d{6}$/;
const IDENTITY = /^[0-9a-f]{64}$/;

export interface PairingTarget {
  address: string;
  code: string;
  /**
   * SHA-256 of the instance's identity (decision 143) in hex. The phone needs it to use a relay
   * (docs/relay.md), and takes it only from here: it was read from the owner's own screen.
   */
  identity?: string;
}

/** The link in the QR code. The phone's camera opens the Pebbo app with it. */
export function pairingLink({ address, code, identity }: PairingTarget): string {
  const query = new URLSearchParams({ address: normalizeAddress(address), code, ...(identity && { identity }) });
  return `${PAIRING_SCHEME}//pair?${query.toString()}`;
}

/** The address and code of a complete pairing link, with the address as it was written. */
function readPairingLink(link: string): PairingTarget | undefined {
  let url: URL;
  try {
    url = new URL(link.trim());
  } catch {
    return undefined;
  }
  if (url.protocol !== PAIRING_SCHEME) return undefined;
  // "pebbo://pair?..." puts "pair" in the host, "pebbo:pair?..." in the path.
  const target = url.host || url.pathname.replace(/^\/+/, '');
  if (target !== 'pair') return undefined;
  const code = url.searchParams.get('code') ?? '';
  const address = url.searchParams.get('address') ?? '';
  if (!CODE.test(code) || !address) return undefined;
  const identity = url.searchParams.get('identity');
  if (identity === null) return { address, code };
  // A damaged identity is no pairing without one: the person would not notice what is missing.
  return IDENTITY.test(identity) ? { address, code, identity } : undefined;
}

/** Read a pairing link from the QR code, or `undefined` if it is not one for a Pebbo on the local network. */
export function parsePairingLink(link: string): PairingTarget | undefined {
  const read = readPairingLink(link);
  try {
    return read && { ...read, address: localAddress(read.address) };
  } catch {
    return undefined;
  }
}

/** Whether a pairing link is complete but leads out of the local network, so an app can say what to change. */
export function isPublicPairingLink(link: string): boolean {
  const read = readPairingLink(link);
  if (!read) return false;
  try {
    localAddress(read.address);
    return false;
  } catch (error) {
    return error instanceof AddressError && error.problem === 'public';
  }
}

export type AddressProblem = 'empty' | 'invalid' | 'scheme' | 'public';

const ADDRESS_MESSAGES: Record<AddressProblem, string> = {
  empty: 'Gib die Adresse deines Pebbos ein.',
  invalid: 'Diese Adresse verstehe ich nicht.',
  scheme: 'Die Adresse muss mit http:// beginnen.',
  public: 'Diese Adresse liegt nicht in deinem Heimnetz.',
};

/** Why an address was refused. Apps with several languages show their own text for `problem`. */
export class AddressError extends Error {
  constructor(readonly problem: AddressProblem) {
    super(ADDRESS_MESSAGES[problem]);
    this.name = 'AddressError';
  }
}

/**
 * Turn what someone typed, such as "192.168.1.20" or "http://pebbo.local:8100/", into the
 * core's base address. Throws an `AddressError` for anything that is not an http address.
 */
export function normalizeAddress(input: string): string {
  const trimmed = input.trim();
  if (!trimmed) throw new AddressError('empty');
  const hasScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(trimmed);
  let url: URL;
  try {
    url = new URL(hasScheme ? trimmed : `http://${trimmed}`);
  } catch {
    throw new AddressError('invalid');
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') throw new AddressError('scheme');
  if (!url.hostname) throw new AddressError('invalid');
  // Without a scheme, someone typed only the host, so the core's default port applies.
  const port = url.port || (hasScheme ? '' : String(DEFAULT_PORT));
  return `${url.protocol}//${url.hostname}${port ? `:${port}` : ''}`;
}

// Names that home routers and mDNS give to devices. None of them is a public top-level domain.
const LOCAL_SUFFIXES = ['.local', '.lan', '.home', '.home.arpa', '.internal', '.localhost'];

/**
 * Whether a URL's host is this device or on the local network, by the same private ranges the core
 * accepts phones from (see core/src/pebbo/access.py). Names are judged by their form only.
 */
export function isLocalHost(hostname: string): boolean {
  const host = hostname.toLowerCase();
  if (host.startsWith('[')) return host === '[::1]' || /^\[f[cd][0-9a-f]{2}:/.test(host);
  if (/^[0-9.]+$/.test(host)) {
    const parts = host.split('.');
    if (parts.length !== 4 || !parts.every((part) => /^(0|[1-9]\d{0,2})$/.test(part) && Number(part) <= 255)) return false;
    const [a, b] = parts.map(Number) as [number, number];
    return a === 127 || a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168);
  }
  if (!/^[a-z0-9-]+(\.[a-z0-9-]+)*$/.test(host)) return false;
  // A name without a dot, such as "pebbo", only exists on the local network.
  return host.includes('.') ? LOCAL_SUFFIXES.some((suffix) => host.endsWith(suffix)) : /^[a-z]/.test(host);
}

/** Like `normalizeAddress`, but only for a Pebbo on the local network. */
export function localAddress(input: string): string {
  const address = normalizeAddress(input);
  if (!isLocalHost(new URL(address).hostname)) throw new AddressError('public');
  return address;
}

export function isPairingCode(code: string): boolean {
  return CODE.test(code);
}
