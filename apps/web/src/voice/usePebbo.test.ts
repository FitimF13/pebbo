import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { FakePeer, mockVoice } from '../test/voice';
import { cleanCaption, usePebbo } from './usePebbo';

const denied = (name: string) => () => {
  throw new DOMException('no', name);
};

async function wake() {
  const { result } = renderHook(() => usePebbo());
  await act(() => result.current.start());
  return result;
}

const says = (type: string, data?: object) => act(() => FakePeer.last.message(type, data));

beforeEach(() => {
  vi.stubGlobal('Audio', class { play() {} });
});

test('connects directly to the core without public servers', async () => {
  mockVoice();
  const pebbo = await wake();
  expect(pebbo.current.status).toBe('connected');
  expect(FakePeer.last.configuration).toEqual({ iceServers: [] });
});

describe('says why it cannot talk', () => {
  test.each([
    ['microphone-blocked', { microphone: denied('NotAllowedError') }],
    ['microphone-missing', { microphone: denied('NotFoundError') }],
    ['microphone-busy', { microphone: denied('NotReadableError') }],
    ['no-voice', { offer: () => new Response(null, { status: 404 }) }],
    ['unreachable', { offer: () => new Response(null, { status: 502 }) }],
    ['unreachable', { offer: () => Promise.reject(new TypeError('Failed to fetch')) }],
  ] as const)('%s', async (problem, browser) => {
    const track = mockVoice(browser);
    const pebbo = await wake();
    expect(pebbo.current).toMatchObject({ status: 'error', problem });
    // The microphone never stays on after a failure.
    if (!('microphone' in browser)) expect(track.stopped).toBe(true);
  });

  test('insecure, when the browser hides the microphone', async () => {
    mockVoice();
    Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: undefined });
    expect((await wake()).current).toMatchObject({ status: 'error', problem: 'insecure' });
  });
});

test('a lost connection is a failure, and a muted microphone stays muted afterwards', async () => {
  mockVoice();
  const pebbo = await wake();
  says('user-transcription', { text: 'Hallo', final: true });
  act(() => pebbo.current.toggleMute());
  act(() => FakePeer.last.breakOff());
  expect(pebbo.current).toMatchObject({ status: 'error', problem: 'lost', heard: '', muted: true });

  await act(() => pebbo.current.start());
  expect(pebbo.current).toMatchObject({ status: 'connected', muted: true });
  // Muted before the first sound could leave the page.
  expect(FakePeer.last.sending).toEqual([false]);
});

test('putting Pebbo to sleep ends everything, including the mute', async () => {
  const track = mockVoice();
  const pebbo = await wake();
  act(() => pebbo.current.toggleMute());
  expect(track.enabled).toBe(false);
  act(() => pebbo.current.stop());
  expect(pebbo.current).toMatchObject({ status: 'idle', problem: undefined, muted: false });
  expect(track.stopped).toBe(true);
});

test('notices an unplugged microphone', async () => {
  const track = mockVoice();
  const pebbo = await wake();
  act(() => void track.dispatchEvent(new Event('ended')));
  await waitFor(() => expect(pebbo.current).toMatchObject({ status: 'error', problem: 'microphone-missing' }));
});

test('stops thinking when a sentence was not meant for it or the conversation is over', async () => {
  mockVoice();
  const pebbo = await wake();
  says('server-message', { type: 'wake', state: 'awake' });
  says('bot-llm-started');
  expect(pebbo.current.state.thinking).toBe(true);
  says('server-message', { type: 'emotion', emotion: 'ignore' });
  expect(pebbo.current.state).toMatchObject({ thinking: false, awake: true });

  says('bot-llm-started');
  says('server-message', { type: 'wake', state: 'asleep' });
  expect(pebbo.current.state).toMatchObject({ thinking: false, awake: false });
});

test('captions drop emphasis markers and emojis', () => {
  expect(cleanCaption('aber ich *weiss* es! 😊')).toBe('aber ich weiss es! ');
});
