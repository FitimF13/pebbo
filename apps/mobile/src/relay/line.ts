/**
 * The way to one Pebbo over its relay (docs/relay.md): opens connections, keeps a session going and
 * carries the requests of the app. It knows one pairing and talks to one address.
 *
 * What the relay says is only a hint. The pairing ends only when the Pebbo itself says so inside a
 * session, which arrives here as the code `ended`.
 */
import { RELAY_CLOSED, type RelayAccess, type RelayCoreMessage, type RelayJoin, type RelayRequest } from '@pebbo/contracts';
import { AppError, type ErrorCode } from '../errors';
import type { Random } from './keys';
import { PhoneSession, SessionBroken, UntrustedOffer } from './session';

/** The part of a WebSocket that is used. */
export interface RelaySocket {
  binaryType: string;
  send(data: string | Uint8Array): void;
  close(): void;
  onopen: (() => void) | null;
  onmessage: ((event: { data: unknown }) => void) | null;
  /** Also called if the connection could not be made. */
  onclose: ((event: { code?: number }) => void) | null;
}

export interface RelayParts {
  open(url: string): RelaySocket;
  random: Random;
  /** Milliseconds of a clock that nobody can set. */
  now(): number;
}

export interface RelayTarget extends RelayAccess {
  token: string;
  /** SHA-256 of the Pebbo's identity, from the QR code. */
  identity: string;
}

export interface RelayReply {
  status: number;
  body: string | null;
}

export type Method = RelayRequest['method'];

/** Connection, offer and the core's first answer. Looking for home before it, it still fits into the time of a request. */
const OPENING_MS = 10_000;
/** Without a question the connection is closed. */
const IDLE_MS = 60_000;
/** The part of a session's time in which it takes new requests. The rest is for their way to the core. */
const USED_SHARE = 0.95;
/** The relay takes 20 new connections of a phone in this time. */
const CONNECTIONS = { most: 15, withinMs: 60_000 };

// The same rule as in the core (pebbo.remote.gate), which decides. Here it saves the way.
const PATH = /^\/api\/app(\/[A-Za-z0-9_-]+)+$/;
const ONLY_AT_HOME = ['/api/app/pair', '/api/app/relay'];
const UNPAIR = '/api/app/me';

/** The connection broke. `sent`: whether the request was on its way, so nobody knows what became of it. */
class Lost extends Error {
  constructor(readonly sent: boolean) {
    super('The connection broke');
  }
}

export class RelayLine {
  #link: Link | undefined;
  readonly #links = new Set<Link>();
  #starts: number[] = [];
  /** Why nothing is asked any more. */
  #over: ErrorCode | undefined;

  constructor(
    private readonly target: RelayTarget,
    private readonly parts: RelayParts,
  ) {}

  /**
   * Ask the Pebbo. Rejects with an `AppError`: `timeout` if nobody knows whether it was done, every
   * other code if it was not. What only reads, and the end of the pairing, is asked for twice.
   */
  async request(method: Method, path: string, body: string | null, signal?: AbortSignal | null): Promise<RelayReply> {
    if (!PATH.test(path) || ONLY_AT_HOME.includes(path)) throw new AppError('onlyAtHome');
    const unpairs = method === 'DELETE' && path === UNPAIR;
    const repeats = method === 'GET' || unpairs;
    for (let again = true; ; again = false) {
      try {
        const reply = await (await this.#ready(signal)).ask(method, path, body, signal);
        if (reply.status !== 401) return reply;
        this.#end('ended');
        throw new AppError('ended');
      } catch (error) {
        if (error instanceof AppError && error.code === 'ended') {
          this.#end('ended');
          if (unpairs) return { status: 204, body: null };
        }
        if (!(error instanceof Lost)) throw error;
        if (error.sent && !repeats) throw new AppError('timeout');
        if (!again || this.#over) throw new AppError(this.#over ?? 'relayDown');
      }
    }
  }

  /** Begin with a new connection. The phone may have been asleep or in another network. */
  renew(): void {
    this.#link?.retire();
    this.#link = undefined;
  }

  close(): void {
    this.#end('relayDown');
  }

  #end(code: ErrorCode): void {
    this.#over ??= code;
    for (const link of this.#links) link.close();
  }

  async #ready(signal?: AbortSignal | null): Promise<Link> {
    if (this.#over) throw new AppError(this.#over);
    if (!this.#link?.fresh) {
      this.renew();
      const now = this.parts.now();
      this.#starts = this.#starts.filter((start) => now - start < CONNECTIONS.withinMs);
      if (this.#starts.length >= CONNECTIONS.most) throw new AppError('relayDown');
      this.#starts.push(now);
      try {
        this.#link = new Link(this.target, this.parts, (link, code) => {
          this.#links.delete(link);
          // Also between two questions.
          if (code === 'ended') this.#end(code);
        });
      } catch {
        // Without random numbers or a socket there is no way.
        throw new AppError('relayDown');
      }
      this.#links.add(this.#link);
    }
    const link = this.#link;
    await givenUp(link.opened, signal);
    return link;
  }
}

/** Rejects with `timeout` once the app gives up. */
export function givenUp<T>(promise: Promise<T>, signal?: AbortSignal | null): Promise<T> {
  if (!signal) return promise;
  return new Promise<T>((resolve, reject) => {
    const stop = () => reject(new AppError('timeout'));
    if (signal.aborted) return stop();
    signal.addEventListener('abort', stop);
    void promise.then(resolve, reject).finally(() => signal.removeEventListener('abort', stop));
  });
}

interface Waiting {
  resolve(reply: RelayReply): void;
  reject(error: Error): void;
}

/** One connection with its one session. */
class Link {
  readonly opened: Promise<void>;
  readonly #socket: RelaySocket;
  readonly #session: PhoneSession;
  /** By the number of the question. `undefined` once the app gave up on it, for its answer may still come. */
  readonly #waiting = new Map<number, Waiting | undefined>();
  #settle: { resolve(): void; reject(error: Error): void } = { resolve: () => undefined, reject: () => undefined };
  #step: 'joining' | 'greeting' | 'opening' | 'open' | 'over' = 'joining';
  #takesUntil = Infinity;
  #retired = false;
  #timer: ReturnType<typeof setTimeout>;

  constructor(
    private readonly target: RelayTarget,
    private readonly parts: RelayParts,
    private readonly gone: (link: Link, code: ErrorCode) => void,
  ) {
    this.#session = new PhoneSession(target.identity, parts.random);
    this.#socket = parts.open(`${target.address}/v1/phone`);
    this.opened = new Promise((resolve, reject) => (this.#settle = { resolve, reject }));
    this.opened.catch(() => undefined);
    this.#timer = setTimeout(() => this.#fail(new AppError('relayDown')), OPENING_MS);
    this.#socket.binaryType = 'arraybuffer';
    this.#socket.onopen = () => {
      // Android closes nothing that is not open yet.
      if (this.#step === 'over') return this.#socket.close();
      const join: RelayJoin = { v: 1, route: target.route, access: target.access };
      this.#socket.send(JSON.stringify(join));
    };
    this.#socket.onmessage = ({ data }) => {
      if (this.#step === 'over') return;
      try {
        this.#take(data);
      } catch (error) {
        this.#fail(new AppError(error instanceof UntrustedOffer ? 'relayUntrusted' : 'relayDown'));
      }
    };
    this.#socket.onclose = ({ code }) => this.#fail(new AppError(code === RELAY_CLOSED.version ? 'relayVersion' : 'relayDown'));
  }

  /** Whether it takes another request. */
  get fresh(): boolean {
    return this.#step !== 'over' && !this.#retired && this.parts.now() < this.#takesUntil && this.#session.left > 0;
  }

  /** Only once `opened`. Also asks what waited for that when it was retired. */
  ask(method: Method, path: string, body: string | null, signal?: AbortSignal | null): Promise<RelayReply> {
    if (this.#step !== 'open' || this.#session.left === 0) return Promise.reject(new Lost(false));
    let sealed: { number: number; frame: Uint8Array };
    try {
      sealed = this.#session.request(method, path, body);
    } catch (error) {
      // A message that is too large. The session goes on without it.
      return Promise.reject(error instanceof RangeError ? new AppError('failed') : new Lost(false));
    }
    const { number, frame } = sealed;
    const answered = new Promise<RelayReply>((resolve, reject) => this.#waiting.set(number, { resolve, reject }));
    clearTimeout(this.#timer);
    try {
      this.#socket.send(frame);
    } catch {
      this.#fail(new AppError('relayDown'));
    }
    return givenUp(answered, signal).catch((error: unknown) => {
      // Without an answer in time the connection may be dead. Others may still get theirs over it.
      if (signal?.aborted && this.#waiting.has(number)) {
        this.#waiting.set(number, undefined);
        this.retire();
      }
      throw error;
    });
  }

  /** Take no more requests, and close once the last one is answered. One that is being opened has some. */
  retire(): void {
    this.#retired = true;
    if (this.#step === 'open' && !this.#awaited) this.close();
  }

  get #awaited(): boolean {
    return [...this.#waiting.values()].some((waiting) => waiting !== undefined);
  }

  close(): void {
    this.#fail(new AppError('relayDown'));
  }

  #take(data: unknown): void {
    if (this.#step === 'joining') {
      const ready = typeof data === 'string' ? (JSON.parse(data) as { v?: unknown; ready?: unknown } | null) : null;
      if (ready?.v !== 1 || ready.ready !== true) throw new SessionBroken('The relay is not ready');
      this.#step = 'greeting';
      this.#socket.send(this.#session.hello);
      return;
    }
    if (!(data instanceof ArrayBuffer)) throw new SessionBroken('This is no frame');
    const frame = new Uint8Array(data);
    if (this.#step === 'greeting') {
      const arrived = this.parts.now();
      this.#takesUntil = arrived + this.#session.accept(frame) * 1000 * USED_SHARE;
      this.#step = 'opening';
      this.#socket.send(this.#session.open(this.target.token, this.target.access));
      return;
    }
    this.#read(this.#session.read(frame));
  }

  #read(message: RelayCoreMessage): void {
    if (message.type === 'ended') {
      this.#fail(new AppError(message.reason === 'unpaired' ? 'ended' : 'relayDown'));
    } else if (message.type === 'opened' && this.#step === 'opening') {
      this.#step = 'open';
      this.#rest();
      this.#settle.resolve();
    } else if (message.type === 'answer' && this.#waiting.has(message.to)) {
      this.#waiting.get(message.to)?.resolve({ status: message.status, body: message.body });
      this.#waiting.delete(message.to);
      if (this.#awaited) return;
      if (this.#retired) this.close();
      else this.#rest();
    } else {
      throw new SessionBroken('A message has no place here');
    }
  }

  #rest(): void {
    clearTimeout(this.#timer);
    this.#timer = setTimeout(() => this.close(), IDLE_MS);
  }

  #fail(error: AppError): void {
    if (this.#step === 'over') return;
    this.#step = 'over';
    clearTimeout(this.#timer);
    this.#session.close();
    this.gone(this, error.code);
    this.#settle.reject(error);
    for (const waiting of this.#waiting.values()) waiting?.reject(error.code === 'ended' ? error : new Lost(true));
    this.#waiting.clear();
    this.#socket.close();
  }
}
