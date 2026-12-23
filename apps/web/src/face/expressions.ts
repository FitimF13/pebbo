import { FACES as SHARED_FACES, type Emotion, type EyeShape, type Expression, type FaceParams } from '@pebbo/contracts';

export type { EyeShape, Expression, MouthShape } from '@pebbo/contracts';

/** The shared faces plus three that only a body with a microphone and a connection needs. */
export type FaceName = Expression | 'waking' | 'muted' | 'offline';

export interface WebFaceParams extends Omit<FaceParams, 'mouth'> {
  mouth: FaceParams['mouth'] | 'wavy';
  /** Differs from `eyes` when Pebbo opens only one eye or looks confused. */
  otherEye?: { shape: EyeShape; scale: number };
}

export const FACES: Record<FaceName, WebFaceParams> = {
  ...SHARED_FACES,
  waking: { ...SHARED_FACES.sleeping, mouth: 'o', otherEye: { shape: 'open', scale: 0.7 } },
  muted: { ...SHARED_FACES.neutral, eyeScale: 0.85, gaze: { x: 0, y: 1 }, mouth: 'flat', blush: 0.2 },
  offline: { ...SHARED_FACES.neutral, eyeScale: 1.15, otherEye: { shape: 'open', scale: 0.7 }, mouth: 'wavy', blush: 0.1 },
};

export interface PebboState {
  connected: boolean;
  awake: boolean;
  userSpeaking: boolean;
  thinking: boolean;
  botSpeaking: boolean;
  emotion?: Emotion | undefined;
  /** Whether the last emotion is still shown after Pebbo finished speaking. */
  emotionLingers: boolean;
}

/** Decide which expression Pebbo shows for the current conversation state. */
export function expressionFor(state: PebboState): Expression {
  if (!state.connected) return 'sleeping';
  if (state.botSpeaking) return state.emotion ?? 'happy';
  if (state.userSpeaking) return 'listening';
  if (state.thinking) return 'thinking';
  if (!state.awake) return 'sleeping';
  if (state.emotion && state.emotionLingers) return state.emotion;
  return 'neutral';
}

/**
 * The one state Pebbo is in. Its light, body, sign and status text all follow it:
 * - `asleep`: not connected, the microphone is off
 * - `waking`: connecting
 * - `failed`: something is missing (see voice/problems.ts)
 * - `dozing`: connected, waits for "Hey Pebbo"
 * - `idle`: awake in an open conversation
 */
export type Mode = 'asleep' | 'waking' | 'failed' | 'dozing' | 'idle' | 'listening' | 'thinking' | 'speaking' | 'muted';

export interface Presence {
  status: 'idle' | 'connecting' | 'connected' | 'error';
  muted: boolean;
  state: PebboState;
}

export function modeOf({ status, muted, state }: Presence): Mode {
  if (status === 'connecting') return 'waking';
  if (status === 'error') return 'failed';
  if (status !== 'connected') return 'asleep';
  // A mute always wins over everything else, so nobody wonders whether Pebbo hears them.
  if (muted) return 'muted';
  if (state.botSpeaking) return 'speaking';
  if (state.userSpeaking) return 'listening';
  if (state.thinking) return 'thinking';
  return state.awake ? 'idle' : 'dozing';
}

export function faceOf(presence: Presence): FaceName {
  const mode = modeOf(presence);
  if (mode === 'waking') return 'waking';
  if (mode === 'failed') return 'offline';
  // A muted Pebbo can still finish its sentence, with the face that belongs to it.
  if (mode === 'muted' && !presence.state.botSpeaking && !presence.state.thinking) return 'muted';
  return expressionFor(presence.state);
}
