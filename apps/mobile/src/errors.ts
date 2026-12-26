/**
 * Everything that can go wrong, as codes. Screens keep the code and show the text of the current
 * language (`strings.errors[code]`), so the core's own German messages never reach the screen and
 * an error on screen follows when the language changes.
 */
import { AddressError, type AddressProblem } from '@pebbo/contracts';

export type ErrorCode =
  /** The core could not be reached. */
  | 'offline'
  /** The core took too long. It may still have done what was asked. */
  | 'timeout'
  /** The core does not know this phone: it was removed there, or this is another Pebbo with the same address. */
  | 'unpaired'
  /** Pebbo is there, but its language model is not. */
  | 'unavailable'
  /** The core is older than this app and does not have what was asked for. */
  | 'outdated'
  /** Someone changed or deleted the entry since this phone read it. Nothing was done. */
  | 'changed'
  /** Nobody knows whether Pebbo did what a message asked for, and sending it again could do it twice. */
  | 'unclear'
  /** The core does not let this person do that. */
  | 'notAllowed'
  | 'failed'
  /** Neither at home nor over the relay. */
  | 'relayDown'
  /** The core, or what the relay says about it, speaks another version of the relay's protocol. */
  | 'relayVersion'
  /** Whoever answered over the relay is not the Pebbo this phone was paired with. It was told nothing. */
  | 'relayUntrusted'
  /** The core does not take this over the relay. Nothing was sent. */
  | 'onlyAtHome'
  /** The Pebbo itself said over the relay that this phone is not paired any more. */
  | 'ended'
  /** The core did not take the code. It does not say why, so that nobody can find out about codes. */
  | 'code'
  /** No answer to the code. Without it the phone has no access, whatever became of the code. */
  | 'pairingLost'
  /** The phone has its access, but the core did not answer the request that confirms it. */
  | 'pairingUnconfirmed'
  /** The core dropped the pairing before the phone confirmed it. */
  | 'pairingEnded'
  | 'codeFormat'
  | 'addressEmpty'
  | 'addressInvalid'
  | 'addressScheme'
  | 'addressPublic'
  | 'storage'
  /** The use of the relay is off, but the phone could not store that. */
  | 'relayStored';

/** Pebbo gave no answer at all. A screen that shows the state of the connection says it once. */
export const isLost = (code: ErrorCode) => LOST.includes(code);
const LOST: ErrorCode[] = ['offline', 'timeout', 'relayDown', 'relayVersion', 'relayUntrusted'];

/**
 * The message can be sent again without asking: Pebbo said that it was not available, or the request never
 * left the phone. A core that knows the id of a message still refuses one that may have had an effect.
 */
export const didNothing = (code: ErrorCode) => NOTHING_DONE.includes(code);
const NOTHING_DONE: ErrorCode[] = ['unavailable', 'onlyAtHome', 'relayDown', 'relayVersion', 'relayUntrusted'];

export class AppError extends Error {
  constructor(readonly code: ErrorCode) {
    super(code);
    this.name = 'AppError';
  }
}

const ADDRESS: Record<AddressProblem, ErrorCode> = {
  empty: 'addressEmpty',
  invalid: 'addressInvalid',
  scheme: 'addressScheme',
  public: 'addressPublic',
};

export function errorCode(error: unknown): ErrorCode {
  if (error instanceof AppError) return error.code;
  if (error instanceof AddressError) return ADDRESS[error.problem];
  return 'failed';
}
