/** The part of the client for a person's own voice (core/src/pebbo/voice_api.py). */
import { VOICE_TERMS, type VoiceAgreement, type VoiceView } from '@pebbo/contracts';

type Request = <T>(method: string, path: string, body?: unknown) => Promise<T>;

/** `outdated` turns the answer of a core without these routes into an error that says so. */
export function voiceCalls(send: Request, outdated: (error: unknown) => never) {
  const request = (method: string, path: string, body?: unknown) => send<VoiceView>(method, path, body).catch(outdated);
  return {
    voice: () => request('GET', '/voice'),
    agreeToVoice: () => request('POST', '/voice/agree', { agreed_to: VOICE_TERMS } satisfies VoiceAgreement),
    pauseVoice: () => request('POST', '/voice/pause'),
    resumeVoice: () => request('POST', '/voice/resume'),
    /** Takes the consent back and deletes the stored voice. */
    withdrawVoice: () => request('DELETE', '/voice'),
  };
}
