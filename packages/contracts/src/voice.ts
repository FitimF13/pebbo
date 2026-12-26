/**
 * A person's own voice (`/api/app/voice`, see core/src/pebbo/voice_api.py and docs/voices.md). Every
 * route acts for the person of the phone's token only, and every one answers with a `VoiceView`.
 */

/**
 * What a person agrees to in this app: Pebbo keeps a fingerprint of their voice on its computer, never
 * a recording, recognises them by it and improves it with what they say. An app that shows other words
 * than these must not send it.
 */
export const VOICE_TERMS = 'voice-1';

/** "ask": a voice is stored, but no consent of this person, so Pebbo does not use it. */
export type VoiceStatus = 'on' | 'paused' | 'ask' | 'off';
export type VoiceAgreedVia = 'conversation' | 'phone' | 'control centre';

/**
 * `GET /api/app/voice`, also the answer of `POST /api/app/voice/pause`, `POST /api/app/voice/resume`
 * and `DELETE /api/app/voice`, which takes the consent back and deletes the stored voice.
 */
export interface VoiceView {
  status: VoiceStatus;
  /** How many samples the stored voice was made of. 0: none is stored. */
  samples: number;
  agreed_at: number | null;
  agreed_via: VoiceAgreedVia | null;
  paused_at: number | null;
  /** Whether this person can agree at all. Not for a child. */
  can_agree: boolean;
  /** Names what the person would agree to. The app can only ask for it if it is `VOICE_TERMS`. */
  asks_for: string;
}

/** `POST /api/app/voice/agree`. The core refuses it if it asks for something else by now. */
export interface VoiceAgreement {
  agreed_to: string;
}
