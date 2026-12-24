/** Why Pebbo cannot talk right now. Each reason has its own text in `t.face.problems`. */
export type VoiceProblem =
  | 'microphone-blocked'
  | 'microphone-missing'
  | 'microphone-busy'
  /** The browser hides the microphone from pages that are not opened on this computer. */
  | 'insecure'
  /** The core runs, but without its voice pipeline. */
  | 'no-voice'
  | 'unreachable'
  /** An open conversation broke off. */
  | 'lost';

export class MicrophoneUnavailable extends Error {}

export class OfferRefused extends Error {
  constructor(readonly status: number) {
    super(`Pebbo did not accept the connection (${status}).`);
  }
}

export function problemOf(cause: unknown): VoiceProblem {
  if (cause instanceof MicrophoneUnavailable) return 'insecure';
  if (cause instanceof OfferRefused && (cause.status === 404 || cause.status === 405)) return 'no-voice';
  if (cause instanceof DOMException) {
    switch (cause.name) {
      case 'NotAllowedError':
      case 'SecurityError':
        return 'microphone-blocked';
      case 'NotFoundError':
      case 'OverconstrainedError':
        return 'microphone-missing';
      case 'NotReadableError':
      case 'AbortError':
        return 'microphone-busy';
    }
  }
  return 'unreachable';
}
