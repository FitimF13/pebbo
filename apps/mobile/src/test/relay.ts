/**
 * A relay in memory with made-up Pebbos behind it, for tests. It speaks docs/relay.md like the real
 * ones, against which App.stage.test.tsx puts the same app.
 */
import { p256 } from '@noble/curves/nist.js';
import { sha256 } from '@noble/hashes/sha2.js';
import {
  readRelayFrame,
  relayFrame,
  relayInfo,
  relaySigned,
  relayTranscript,
  type RelayAccess,
  type RelayCoreMessage,
  type RelayEnd,
  type RelayPhoneMessage,
} from '@pebbo/contracts';
import type { Fetch } from '../api/client';
import { hex, joined, unhex, utf8 } from '../relay/bytes';
import { open, seal } from '../relay/hpke';
import { newKey, publicKeyOf } from '../relay/keys';
import type { RelaySocket } from '../relay/line';

export const RELAY_ADDRESS = 'wss://relay.example.org';
export const random = (length: number) => globalThis.crypto.getRandomValues(new Uint8Array(length));
const KEY_PREFIX = unhex('3059301306072a8648ce3d020106082a8648ce3d030107034200');
const word = (length: number) => hex(random(length));

/** One phone that may come, by its token. */
type Admitted = { token: string; access: string };

/** The end of a made-up Pebbo that is connected to the relay. */
export class RelayedPebbo {
  readonly route = word(8);
  private readonly anchorKey = newKey(random);
  readonly anchor = joined(utf8('made-up certificate'), KEY_PREFIX, publicKeyOf(this.anchorKey), utf8('end'));
  readonly identity = hex(sha256(this.anchor));
  readonly admitted: Admitted[] = [];
  connected = true;
  /** For how many seconds its sessions take requests. */
  seconds = 600;
  /** Requests that arrived over the relay. */
  readonly calls: string[] = [];
  /** What is done instead of the answer to a request: nothing is sent, or the connection breaks. */
  instead: ((call: string) => 'silence' | 'cut' | undefined) | undefined;
  /** Changes an offer on its way. */
  forged: ((offer: Uint8Array) => Uint8Array) | undefined;

  constructor(
    readonly address: string,
    private readonly answer: Fetch,
  ) {}

  /** What the phone gets at home. */
  admit(token: string): RelayAccess {
    const access = word(16);
    this.admitted.push({ token, access });
    return { address: RELAY_ADDRESS, route: this.route, access };
  }

  offer(phoneKey: Uint8Array): { coreKey: Uint8Array; name: Uint8Array; frame: Uint8Array } {
    const coreKey = newKey(random);
    const [fingerprint, validSeconds] = [sha256(this.anchor), this.seconds];
    const name = sha256(relayTranscript({ fingerprint, phoneKey, coreKey: publicKeyOf(coreKey), validSeconds }));
    const signature = p256.sign(relaySigned(name), this.anchorKey, { format: 'compact', extraEntropy: random(32) });
    const seconds = Uint8Array.of(validSeconds >> 8, validSeconds & 255);
    const frame = joined(Uint8Array.of(1, 2), seconds, publicKeyOf(coreKey), signature, this.anchor);
    return { coreKey, name, frame: this.forged ? this.forged(frame) : frame };
  }

  async carryOut(token: string, method: string, path: string, body: string | null): Promise<{ status: number; body: string | null }> {
    this.calls.push(`${method} ${path.replace('/api/app', '')}`);
    const headers = { Authorization: `Bearer ${token}` };
    const response = await this.answer(`${this.address}${path}`, { method, headers, ...(body === null ? {} : { body }) });
    return { status: response.status, body: (await response.text()) || null };
  }
}

export class FakeRelay {
  /** Whether the phone reaches it at all. */
  reachable = true;
  /** Closes every new connection with this code. */
  refuses: number | undefined;
  /** Every address that was opened. */
  readonly opened: string[] = [];
  /** Everything that passed or was said to it, as it would read it. */
  readonly seen: string[] = [];
  readonly connections: FakeSocket[] = [];

  constructor(readonly pebbos: RelayedPebbo[]) {}

  open = (url: string): RelaySocket => {
    this.opened.push(url);
    const socket = new FakeSocket(this);
    this.connections.push(socket);
    return socket;
  };

  /** The connections that stand. */
  get standing(): FakeSocket[] {
    return this.connections.filter(({ over }) => !over);
  }

  /** Every connection breaks. */
  cut(): void {
    for (const socket of this.standing) socket.end(1006);
  }
}

/** The phone's end of a connection, and behind it the relay and the core's session. */
export class FakeSocket implements RelaySocket {
  binaryType = 'blob';
  onopen: RelaySocket['onopen'] = null;
  onmessage: RelaySocket['onmessage'] = null;
  onclose: RelaySocket['onclose'] = null;
  over = false;
  private opened = false;
  private pebbo: RelayedPebbo | undefined;
  private session: { phoneKey: Uint8Array; coreKey: Uint8Array; name: Uint8Array } | undefined;
  private phone: Admitted | undefined;
  private secret = '';
  private received = 0;
  private sent = 0;

  constructor(private readonly relay: FakeRelay) {
    setTimeout(() => {
      if (!relay.reachable) this.end(1006);
      else if (relay.refuses !== undefined) this.end(relay.refuses);
      else {
        this.opened = true;
        this.onopen?.();
      }
    });
  }

  send(data: string | Uint8Array): void {
    if (this.over) throw new Error('The connection is closed');
    this.relay.seen.push(typeof data === 'string' ? data : new TextDecoder('latin1').decode(data));
    setTimeout(() => void this.take(data));
  }

  /** Like React Native on Android: before it is open, closing does nothing, and it opens all the same. */
  close(): void {
    if (this.opened) this.over = true;
  }

  /** The other side ends it. */
  end(code: number): void {
    if (this.over) return;
    this.over = true;
    this.onclose?.({ code });
  }

  /** The core says why it ends the session, and ends it. */
  finish(reason: RelayEnd): void {
    this.say({ type: 'ended', secret: this.secret, reason });
    this.end(4410);
  }

  /** Something reaches the phone. */
  deliver(data: string | Uint8Array): void {
    if (!this.over) this.onmessage?.({ data: typeof data === 'string' ? data : data.slice().buffer });
  }

  say(message: RelayCoreMessage): void {
    if (!this.session) throw new Error('There is no session');
    const { phoneKey, name } = this.session;
    const text = utf8(JSON.stringify(message));
    const padded = new Uint8Array(Math.ceil(text.length / 256) * 256).fill(0x20);
    padded.set(text);
    this.deliver(relayFrame(seal(phoneKey, relayInfo('core', name, this.sent++), padded, newKey(random))));
  }

  private async take(data: string | Uint8Array): Promise<void> {
    if (this.over) return;
    if (typeof data === 'string') {
      const { route, access } = JSON.parse(data) as { route: string; access: string };
      this.pebbo = this.relay.pebbos.find((pebbo) => pebbo.connected && pebbo.route === route);
      this.phone = this.pebbo?.admitted.find((phone) => phone.access === access);
      if (!this.phone) return this.end(4404);
      return this.deliver('{"v":1,"ready":true}');
    }
    const pebbo = this.pebbo!;
    if (data[1] === 1) {
      const phoneKey = data.slice(2);
      const { coreKey, name, frame } = pebbo.offer(phoneKey);
      this.session = { phoneKey, coreKey, name };
      return this.deliver(frame);
    }
    const { enc, ciphertext } = readRelayFrame(data)!;
    const plain = open(this.session!.coreKey, relayInfo('phone', this.session!.name, this.received++), enc, ciphertext);
    const message = JSON.parse(new TextDecoder().decode(plain)) as RelayPhoneMessage;
    if (message.type === 'open') {
      this.secret = message.secret;
      if (!pebbo.admitted.some(({ token, access }) => token === message.token && access === message.access)) {
        return this.finish('unpaired');
      }
      return this.say({ type: 'opened', secret: this.secret });
    }
    const number = this.received - 1;
    const token = this.phone!.token;
    const instead = pebbo.instead?.(`${message.method} ${message.path.replace('/api/app', '')}`);
    if (instead === 'silence') return;
    const { status, body } = await pebbo.carryOut(token, message.method, message.path, message.body);
    if (instead === 'cut') return this.end(1006);
    if (this.over) return;
    if (message.method === 'DELETE' && message.path === '/api/app/me') {
      pebbo.admitted.splice(pebbo.admitted.findIndex((phone) => phone.token === token), 1, { token: '', access: this.phone!.access });
      return this.finish('unpaired');
    }
    this.say({ type: 'answer', secret: this.secret, to: number, status, body });
  }
}
