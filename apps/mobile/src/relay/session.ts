/**
 * The phone's side of one session with its own Pebbo over the relay, without the connection itself.
 * docs/relay.md says what is checked and in which order. Whatever fails ends the session for good.
 */
import { sha256 } from '@noble/hashes/sha2.js';
import {
  readRelayFrame,
  readRelayMessage,
  readRelayOffer,
  RELAY_LIMITS,
  relayAnchorKey,
  relayFrame,
  relayHello,
  relayInfo,
  relaySigned,
  relayTranscript,
  writeRelayMessage,
  type RelayCoreMessage,
  type RelayPhoneMessage,
  type RelayRequest,
} from '@pebbo/contracts';
import { hex } from './bytes';
import { open, seal } from './hpke';
import { isSigned, newKey, publicKeyOf, type Random } from './keys';

/** The offer is not from the Pebbo this phone was paired with. Nothing but the hello was sent. */
export class UntrustedOffer extends Error {
  override name = 'UntrustedOffer';
}

/** A frame that does not belong here, or a session that is over. */
export class SessionBroken extends Error {
  override name = 'SessionBroken';
}

const ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';

function base64url(bytes: Uint8Array): string {
  let text = '';
  for (let at = 0; at < bytes.length; at += 3) {
    const [first = 0, second = 0, third = 0] = bytes.subarray(at, at + 3);
    const group = (first << 16) | (second << 8) | third;
    const digits = [group >> 18, (group >> 12) & 63, (group >> 6) & 63, group & 63].slice(0, bytes.length - at + 1);
    text += digits.map((digit) => ALPHABET[digit]).join('');
  }
  return text;
}

export class PhoneSession {
  /** The first frame. */
  readonly hello: Uint8Array;
  readonly #key: Uint8Array;
  readonly #secret: string;
  #agreed: { name: Uint8Array; coreKey: Uint8Array } | undefined;
  #sent = 0;
  #received = 0;
  #over = false;

  /** `fingerprint` comes from the QR code and nowhere else. `known` is only for the fixed examples. */
  constructor(
    private readonly fingerprint: string,
    private readonly random: Random,
    known?: { key: Uint8Array; secret: string },
  ) {
    this.#key = known?.key ?? newKey(random);
    this.#secret = known?.secret ?? base64url(random(32));
    this.hello = relayHello(publicKeyOf(this.#key));
  }

  /** Check the core's answer to the hello. Returns for how many seconds the session takes requests. */
  accept(frame: Uint8Array): number {
    if (this.#over || this.#agreed) throw new SessionBroken('There is no offer to wait for');
    const offer = readRelayOffer(frame);
    if (!offer) return this.#refuse('This is no offer');
    const fingerprint = sha256(offer.anchor);
    if (hex(fingerprint) !== this.fingerprint) return this.#refuse('This is another instance');
    const anchorKey = relayAnchorKey(offer.anchor);
    if (!anchorKey) return this.#refuse('The anchor has no key');
    const { coreKey, validSeconds } = offer;
    const phoneKey = publicKeyOf(this.#key);
    const name = sha256(relayTranscript({ fingerprint, phoneKey, coreKey, validSeconds }));
    if (!isSigned(offer.signature, relaySigned(name), anchorKey)) return this.#refuse('The signature is wrong');
    this.#agreed = { name, coreKey };
    return validSeconds;
  }

  /** How many messages the phone may still send. */
  get left(): number {
    return RELAY_LIMITS.messages - this.#sent;
  }

  /** The phone's first message. */
  open(token: string, access: string): Uint8Array {
    return this.#seal({ type: 'open', secret: this.#secret, token, access }).frame;
  }

  /** `number` is what the answer refers to. Throws a `RangeError`, and changes nothing, if it is too large. */
  request(method: RelayRequest['method'], path: string, body: string | null): { number: number; frame: Uint8Array } {
    return this.#seal({ type: 'request', secret: this.#secret, method, path, body });
  }

  read(frame: Uint8Array): RelayCoreMessage {
    const agreed = this.#going();
    let message: RelayCoreMessage | undefined;
    try {
      const parts = readRelayFrame(frame);
      const info = relayInfo('core', agreed.name, this.#received);
      message = parts && readRelayMessage(open(this.#key, info, parts.enc, parts.ciphertext), this.#secret);
    } catch {
      message = undefined;
    }
    if (!message) {
      this.close();
      throw new SessionBroken('A frame does not belong here');
    }
    this.#received += 1;
    return message;
  }

  /** Forget the key. Nothing can be sent or read any more. */
  close(): void {
    this.#over = true;
    this.#key.fill(0);
  }

  #seal(message: RelayPhoneMessage): { number: number; frame: Uint8Array } {
    const { name, coreKey } = this.#going();
    if (this.left === 0) throw new SessionBroken('No more messages in this session');
    const plaintext = writeRelayMessage(message);
    const number = this.#sent;
    this.#sent += 1;
    const key = newKey(this.random);
    try {
      return { number, frame: relayFrame(seal(coreKey, relayInfo('phone', name, number), plaintext, key)) };
    } finally {
      key.fill(0);
    }
  }

  #going(): { name: Uint8Array; coreKey: Uint8Array } {
    if (this.#over || !this.#agreed) throw new SessionBroken('There is no session');
    return this.#agreed;
  }

  #refuse(why: string): never {
    this.close();
    throw new UntrustedOffer(why);
  }
}
