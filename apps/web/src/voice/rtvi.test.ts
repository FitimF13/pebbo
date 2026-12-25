import { describe, expect, test } from 'vitest';
import { parseMessage } from './rtvi';

const message = (type: string, data?: object) => JSON.stringify({ label: 'rtvi-ai', type, data });

describe('parseMessage', () => {
  test('maps speaking and thinking events', () => {
    expect(parseMessage(message('user-started-speaking'))).toEqual({ kind: 'user-speaking', speaking: true });
    expect(parseMessage(message('bot-stopped-speaking'))).toEqual({ kind: 'bot-speaking', speaking: false });
    expect(parseMessage(message('bot-llm-started'))).toEqual({ kind: 'thinking' });
  });

  test('shows the turns Pebbo took up and the sentences it said', () => {
    expect(parseMessage(message('server-message', { type: 'heard', text: ' Hallo ' }))).toEqual({ kind: 'heard', text: 'Hallo' });
    expect(parseMessage(message('server-message', { type: 'says', text: 'Hallo Sara!' }))).toEqual({ kind: 'says', text: 'Hallo Sara!' });
    expect(parseMessage(message('server-message', { type: 'heard', text: ' ' }))).toBeUndefined();
    expect(parseMessage(message('server-message', { type: 'says', text: 7 }))).toBeUndefined();
    expect(parseMessage(message('server-message', { type: 'phase', phase: 'transcript' }))).toBeUndefined();
  });

  test('shows no text the speech library reports on its own', () => {
    // What speech recognition heard before Pebbo sorted it, and what the model or the voice was given.
    const marker = 'Zimtstern Vorrat';
    for (const type of [
      'user-transcription',
      'user-input',
      'stt-raw-text',
      'user-llm-text',
      'bot-llm-text',
      'bot-transcription',
      'bot-output',
      'bot-tts-text',
      'llm-raw-text',
      'error',
    ]) {
      const raw = message(type, { text: marker, final: true, spoken: true, error: marker });
      expect(parseMessage(raw), type).toBeUndefined();
    }
  });

  test('reads wake and emotion server messages and rejects unknown emotions', () => {
    expect(parseMessage(message('server-message', { type: 'wake', state: 'awake' }))).toEqual({ kind: 'wake', awake: true });
    expect(parseMessage(message('server-message', { type: 'emotion', emotion: 'proud' }))).toEqual({ kind: 'emotion', emotion: 'proud' });
    expect(parseMessage(message('server-message', { type: 'emotion', emotion: 'evil' }))).toBeUndefined();
    expect(parseMessage(message('server-message', { type: 'emotion', emotion: 'ignore' }))).toEqual({ kind: 'ignored' });
  });

  test('ignores foreign or broken messages', () => {
    expect(parseMessage('not json')).toBeUndefined();
    expect(parseMessage(JSON.stringify({ label: 'other', type: 'bot-ready' }))).toBeUndefined();
  });
});
