/** Messages the core sends over the WebRTC data channel (Pipecat's RTVI protocol). */

import { isEmotion, type Emotion } from '@pebbo/contracts';

export type { Emotion };

export const RTVI_LABEL = 'rtvi-ai';
export const RTVI_VERSION = '2.3.0';

export type PebboEvent =
  | { kind: 'ready' }
  | { kind: 'user-speaking'; speaking: boolean }
  | { kind: 'bot-speaking'; speaking: boolean }
  | { kind: 'bot-interrupted' }
  | { kind: 'thinking' }
  | { kind: 'heard'; text: string }
  | { kind: 'says'; text: string }
  | { kind: 'wake'; awake: boolean }
  | { kind: 'emotion'; emotion: Emotion }
  /** Pebbo decided that the sentence was not meant for it and stays silent. */
  | { kind: 'ignored' };

interface RtviMessage {
  label?: string;
  type?: string;
  data?: Record<string, unknown>;
}

/** Translate one raw data channel message into a Pebbo event, or nothing if it is irrelevant. */
export function parseMessage(raw: string): PebboEvent | undefined {
  let message: RtviMessage;
  try {
    message = JSON.parse(raw) as RtviMessage;
  } catch {
    return undefined;
  }
  if (message.label !== RTVI_LABEL) return undefined;
  const data = message.data ?? {};
  switch (message.type) {
    case 'bot-ready':
      return { kind: 'ready' };
    case 'user-started-speaking':
      return { kind: 'user-speaking', speaking: true };
    case 'user-stopped-speaking':
      return { kind: 'user-speaking', speaking: false };
    case 'bot-started-speaking':
      return { kind: 'bot-speaking', speaking: true };
    case 'bot-stopped-speaking':
      return { kind: 'bot-speaking', speaking: false };
    case 'bot-interrupted':
      return { kind: 'bot-interrupted' };
    case 'bot-llm-started':
      return { kind: 'thinking' };
    case 'server-message':
      return parseServerMessage(data);
    default:
      return undefined;
  }
}

/**
 * Pebbo's own messages. Words come in these only: a turn Pebbo took up and a sentence it said.
 * What speech recognition heard besides that is not sent, so the app has nothing else to show.
 */
function parseServerMessage(data: Record<string, unknown>): PebboEvent | undefined {
  if (data.type === 'heard' || data.type === 'says') {
    const text = typeof data.text === 'string' ? data.text.trim() : '';
    return text ? { kind: data.type, text } : undefined;
  }
  if (data.type === 'wake') return { kind: 'wake', awake: data.state === 'awake' };
  if (data.type === 'emotion' && data.emotion === 'ignore') return { kind: 'ignored' };
  if (data.type === 'emotion' && isEmotion(data.emotion)) {
    return { kind: 'emotion', emotion: data.emotion };
  }
  return undefined;
}

export function clientReadyMessage(): string {
  return JSON.stringify({
    label: RTVI_LABEL,
    type: 'client-ready',
    id: crypto.randomUUID(),
    data: { version: RTVI_VERSION, about: { library: 'pebbo-web' } },
  });
}
