/**
 * Whether one pairing may use a relay (decision 171). It is off until the person agrees to the address
 * that is shown to them. For another address the app asks again.
 */
import type { RelayAccess } from '@pebbo/contracts';
import { AppError } from '../errors';
import type { Credentials } from '../pairing';
import { readAccess, sameAccess } from './access';
import type { Way, WayState } from './way';

export interface AwayState extends WayState {
  /** Whether the phone could recognise this Pebbo away from home. Only the QR code tells it how. */
  possible: boolean;
  /** The relay the person agreed to. */
  address: string | undefined;
  /** Another one, which the Pebbo uses by now. */
  moved: RelayAccess | undefined;
}

interface AwayParts {
  way: Way;
  /** `GET /relay` at the Pebbo. */
  ask(): Promise<unknown>;
  /** Store the relay with the pairing, or that there is none. */
  keep(relay: RelayAccess | undefined): Promise<void>;
}

export class Away {
  state: AwayState;
  #relay: RelayAccess | undefined;
  #moved: RelayAccess | undefined;
  #home = false;
  /** Counts the decisions about the relay. Only the newest one takes effect. */
  #choice = 0;
  readonly #possible: boolean;
  readonly #listeners = new Set<() => void>();

  constructor(
    { identity, relay }: Pick<Credentials, 'identity' | 'relay'>,
    private readonly parts: AwayParts,
  ) {
    this.#relay = relay;
    this.#possible = identity !== undefined;
    this.state = this.#read();
    parts.way.subscribe(() => {
      const home = parts.way.state.place === 'home';
      if (home && !this.#home) void this.#refresh();
      this.#home = home;
      this.#changed();
    });
  }

  subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  };

  /** Ask the Pebbo at home for its relay. `undefined` if the owner has none switched on. */
  async offer(): Promise<RelayAccess | undefined> {
    const answer = await this.parts.ask();
    if (answer === null) return undefined;
    const access = readAccess(answer);
    if (!access) throw new AppError('failed');
    return access;
  }

  /** The person agreed to this relay. */
  async agree(relay: RelayAccess): Promise<void> {
    await this.#use(relay);
    // Shows at once which way it is now.
    void this.parts.ask().catch(() => undefined);
  }

  /** Switch it off and forget the relay. This counts at once, also if it cannot be stored. */
  async forget(): Promise<void> {
    this.#choice += 1;
    this.#take(undefined);
    await this.parts.keep(undefined).catch(() => {
      throw new AppError('relayStored');
    });
  }

  /** This counts only once it is stored, and if nothing else was decided meanwhile. */
  async #use(relay: RelayAccess): Promise<void> {
    const choice = (this.#choice += 1);
    await this.parts.keep(relay).catch(() => {
      throw new AppError('storage');
    });
    if (choice === this.#choice) this.#take(relay);
  }

  #take(relay: RelayAccess | undefined): void {
    this.#relay = relay;
    this.#moved = undefined;
    this.parts.way.use(relay);
    this.#changed();
  }

  /** The access belongs to one pairing and one place at the relay, and the owner may have changed that. */
  async #refresh(): Promise<void> {
    const [before, choice] = [this.#relay, this.#choice];
    if (!before) return;
    const now = await this.offer().catch(() => undefined);
    // Without an answer, or while the owner has it switched off, the known way stays.
    if (!now || choice !== this.#choice || sameAccess(now, before)) return;
    if (now.address === before.address) return this.#use(now).catch(() => undefined);
    this.#moved = now;
    this.#changed();
  }

  #read(): AwayState {
    return { ...this.parts.way.state, possible: this.#possible, address: this.#relay?.address, moved: this.#moved };
  }

  #changed(): void {
    this.state = this.#read();
    for (const listener of this.#listeners) listener();
  }
}
