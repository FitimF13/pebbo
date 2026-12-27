/**
 * Which way the requests of one pairing take (decision 171): at home directly to the stored address,
 * otherwise over the relay, if the person agreed to it. There is no third way, and none is weaker
 * than the person was told.
 *
 * Whether the phone is at home, it finds out by asking the stored address without its token. Any
 * Pebbo answers that with 401. Which one it is, only the relay's session proves.
 */
import type { RelayAccess } from '@pebbo/contracts';
import type { Fetch } from '../api/client';
import { AppError, errorCode, type ErrorCode } from '../errors';
import { givenUp, RelayLine, type Method, type RelayParts } from './line';

export interface WayState {
  /** Where the last answer came from. `undefined` until there is one, and after none came. */
  place: 'home' | 'away' | undefined;
  /** Why none came over the relay. */
  problem: ErrorCode | undefined;
}

export interface WayParts {
  fetch: Fetch;
  relay: RelayParts;
}

/** The stored parts of a pairing that matter here. */
interface Paired {
  address: string;
  token: string;
  identity?: string;
}

/**
 * Whether a Pebbo answered, and not the page or the sign-in of a router. It answers with JSON or with
 * nothing, and refuses a phone by asking for a token.
 */
const isPebbos = ({ status, headers }: Response) =>
  (status === 204 || headers.get('Content-Type')?.startsWith('application/json') === true) &&
  (status !== 401 || headers.get('WWW-Authenticate') === 'Bearer');

const LOOK_MS = 3_000;
/** How long an answer from home, or none, is believed. */
const HOME_MS = 10_000;
const AWAY_MS = 30_000;
/** How long another Pebbo at the same address is remembered, unless it is gone before. */
const STRANGER_MS = 300_000;
/** The relay could not tell anything about the pairing, and nothing was carried out. */
const UNTOLD: ErrorCode[] = ['relayDown', 'relayVersion', 'relayUntrusted', 'onlyAtHome'];

export class Way {
  state: WayState = { place: undefined, problem: undefined };
  #line: RelayLine | undefined;
  #seen: { place: 'home' | 'away'; at: number } | undefined;
  #looking: Promise<'home' | 'away'> | undefined;
  /** Counts the places the phone may have been in. What was asked in an earlier one says nothing about this one. */
  #turn = 0;
  /** When something at the stored address refused the token. */
  #stranger: number | undefined;
  readonly #listeners = new Set<() => void>();

  constructor(
    private readonly paired: Paired,
    relay: RelayAccess | undefined,
    private readonly parts: WayParts,
  ) {
    this.use(relay);
  }

  subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  };

  /** Use this relay from now on, or none. */
  use(relay: RelayAccess | undefined): void {
    this.#line?.close();
    const { token, identity } = this.paired;
    this.#line = relay && identity ? new RelayLine({ ...relay, token, identity }, this.parts.relay) : undefined;
    this.#tell(undefined);
  }

  /** The phone may be somewhere else by now. */
  unsure(): void {
    this.#turn += 1;
    this.#looking = undefined;
    this.#seen = undefined;
    this.#stranger = undefined;
    this.#line?.renew();
  }

  close(): void {
    this.#listeners.clear();
    this.#line?.close();
  }

  /** Like `fetch`, for the addresses of this Pebbo. Rejects with an `AppError` if the relay failed. */
  fetch: Fetch = async (url, init = {}) => {
    const line = this.#line;
    if (!line) return this.parts.fetch(url, init);
    if ((await this.#where(init.signal)) === 'away') return this.#over(line, url, init);
    const turn = this.#turn;
    let response: Response | undefined;
    let failure: unknown;
    try {
      response = await this.parts.fetch(url, init);
    } catch (error) {
      failure = error;
    }
    if (!response || (response.status !== 401 && !isPebbos(response))) {
      if (turn === this.#turn) this.#seen = undefined;
      // Nobody knows whether it arrived, so only what reads is asked for again.
      const again = init.method === 'GET' && !init.signal?.aborted;
      if (again && (await this.#where(init.signal)) === 'away') return this.#over(line, url, init);
      this.#tell(undefined);
      if (response) return response;
      throw failure;
    }
    if (response.status !== 401) {
      if (turn === this.#turn) {
        this.#found('home');
        this.#tell('home');
      }
      return response;
    }
    if (turn === this.#turn) {
      this.#stranger = this.#now();
      this.#found('away');
    }
    return this.#over(line, url, init).catch((error: unknown) => {
      if (UNTOLD.includes(errorCode(error))) return response;
      throw error;
    });
  };

  async #over(line: RelayLine, url: string, init: RequestInit): Promise<Response> {
    const path = url.slice(this.paired.address.length);
    const body = typeof init.body === 'string' ? init.body : null;
    try {
      const reply = await line.request((init.method ?? 'GET') as Method, path, body, init.signal);
      if (line === this.#line) this.#tell('away');
      return new Response(reply.body, { status: reply.status });
    } catch (error) {
      if (error instanceof AppError && error.code !== 'onlyAtHome' && line === this.#line) {
        // The phone may be home by now.
        if (this.#stranger === undefined) this.#seen = undefined;
        this.#tell(undefined, error.code);
      }
      throw error;
    }
  }

  async #where(signal?: AbortSignal | null): Promise<'home' | 'away'> {
    const seen = this.#seen;
    if (seen && this.#now() - seen.at < (seen.place === 'home' ? HOME_MS : AWAY_MS)) return seen.place;
    const looking = this.#look();
    // Meanwhile the relay goes on.
    return seen?.place === 'away' ? 'away' : givenUp(looking, signal);
  }

  #look(): Promise<'home' | 'away'> {
    const turn = this.#turn;
    this.#looking ??= this.#somePebbo().then((there) => {
      if (turn !== this.#turn) return this.#look();
      this.#looking = undefined;
      const { at, place } = { at: this.#stranger, place: there ? 'home' : 'away' } as const;
      if (!there || (at !== undefined && this.#now() - at >= STRANGER_MS)) this.#stranger = undefined;
      return this.#found(this.#stranger === undefined ? place : 'away');
    });
    return this.#looking;
  }

  async #somePebbo(): Promise<boolean> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), LOOK_MS);
    const { address } = this.paired;
    try {
      const init: RequestInit = { method: 'GET', redirect: 'error', signal: controller.signal };
      const answer = await givenUp(this.parts.fetch(`${address}/api/app/me`, init), controller.signal);
      return answer.status === 401 && isPebbos(answer) && !answer.redirected;
    } catch {
      return false;
    } finally {
      clearTimeout(timer);
    }
  }

  #found(place: 'home' | 'away'): 'home' | 'away' {
    // What is under way over the relay still arrives.
    if (place === 'home' && this.#seen?.place !== 'home') this.#line?.renew();
    this.#seen = { place, at: this.#now() };
    return place;
  }

  #tell(place: WayState['place'], problem?: ErrorCode): void {
    if (this.state.place === place && this.state.problem === problem) return;
    this.state = { place, problem };
    for (const listener of this.#listeners) listener();
  }

  #now(): number {
    return this.parts.relay.now();
  }
}
