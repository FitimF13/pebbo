/** The made-up voice recognition of the demo. Nothing is recorded, stored or sent. */
import { VOICE_TERMS, type VoiceView } from '@pebbo/contracts';
import type { DataClient } from '../api/client';

type VoiceCalls = Pick<DataClient, 'voice' | 'agreeToVoice' | 'pauseVoice' | 'resumeVoice' | 'withdrawVoice'>;

export function demoVoice(): VoiceCalls {
  const off: VoiceView = {
    status: 'off',
    samples: 0,
    agreed_at: null,
    agreed_via: null,
    paused_at: null,
    can_agree: true,
    asks_for: VOICE_TERMS,
  };
  let view = off;
  const now = () => Date.now() / 1000;
  return {
    voice: async () => view,
    agreeToVoice: async () => (view = { ...off, status: 'on', agreed_at: now(), agreed_via: 'phone' }),
    pauseVoice: async () => (view = { ...view, status: 'paused', paused_at: now() }),
    resumeVoice: async () => (view = { ...view, status: 'on', paused_at: null }),
    withdrawVoice: async () => (view = off),
  };
}
