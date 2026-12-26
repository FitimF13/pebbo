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
  /** The core no longer knows this phone: it was removed in the control centre. */
  | 'unpaired'
  /** Pebbo is there, but its language model is not. */
  | 'unavailable'
  /** The core is older than this app and does not have what was asked for. */
  | 'outdated'
  /** Someone changed or deleted the entry since this phone read it. Nothing was done. */
  | 'changed'
  /** The core does not let this person do that. */
  | 'notAllowed'
  /** Another Pebbo answers at this address: two paired ones have the same one, in different networks. */
  | 'stranger'
  | 'failed'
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
  | 'storage';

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
