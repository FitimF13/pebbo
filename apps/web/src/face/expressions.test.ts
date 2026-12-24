import { describe, expect, test } from 'vitest';
import { expressionFor, faceOf, modeOf, type PebboState } from './expressions';

const awake: PebboState = {
  connected: true, awake: true, userSpeaking: false, thinking: false, botSpeaking: false, emotionLingers: false,
};

describe('expressionFor', () => {
  test('sleeps when disconnected or not woken up', () => {
    expect(expressionFor({ ...awake, connected: false })).toBe('sleeping');
    expect(expressionFor({ ...awake, awake: false })).toBe('sleeping');
  });

  test('listens, thinks and speaks with the reply emotion', () => {
    expect(expressionFor({ ...awake, userSpeaking: true })).toBe('listening');
    expect(expressionFor({ ...awake, thinking: true })).toBe('thinking');
    expect(expressionFor({ ...awake, botSpeaking: true, emotion: 'surprised' })).toBe('surprised');
    expect(expressionFor({ ...awake, botSpeaking: true })).toBe('happy');
  });

  test('keeps the emotion briefly after speaking, then relaxes', () => {
    expect(expressionFor({ ...awake, emotion: 'proud', emotionLingers: true })).toBe('proud');
    expect(expressionFor({ ...awake, emotion: 'proud', emotionLingers: false })).toBe('neutral');
  });
});

describe('modeOf and faceOf', () => {
  const connected = { status: 'connected', muted: false, state: awake } as const;

  test('show the connection before the conversation', () => {
    const asleep = { ...awake, connected: false, awake: false };
    expect(modeOf({ status: 'idle', muted: false, state: asleep })).toBe('asleep');
    expect(modeOf({ status: 'connecting', muted: false, state: asleep })).toBe('waking');
    expect(faceOf({ status: 'connecting', muted: false, state: asleep })).toBe('waking');
    // Muted before, but without a connection that is not what matters.
    expect(modeOf({ status: 'error', muted: true, state: asleep })).toBe('failed');
    expect(faceOf({ status: 'error', muted: true, state: asleep })).toBe('offline');
  });

  test('follow the turns of a conversation', () => {
    expect(modeOf({ ...connected, state: { ...awake, awake: false } })).toBe('dozing');
    expect(modeOf(connected)).toBe('idle');
    expect(modeOf({ ...connected, state: { ...awake, userSpeaking: true } })).toBe('listening');
    expect(modeOf({ ...connected, state: { ...awake, thinking: true } })).toBe('thinking');
    // Pebbo talks and hears a voice at the same time: it is still the one talking.
    expect(modeOf({ ...connected, state: { ...awake, botSpeaking: true, userSpeaking: true } })).toBe('speaking');
  });

  test('never hide a mute, but let Pebbo finish its sentence', () => {
    const muted = { ...connected, muted: true };
    expect(modeOf({ ...muted, state: { ...awake, botSpeaking: true, emotion: 'proud' } })).toBe('muted');
    expect(faceOf({ ...muted, state: { ...awake, botSpeaking: true, emotion: 'proud' } })).toBe('proud');
    expect(faceOf({ ...muted, state: { ...awake, userSpeaking: true } })).toBe('muted');
  });
});
