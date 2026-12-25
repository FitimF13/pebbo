import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { FakePeer, mockVoice } from '../test/voice';
import { CONNECT_TIMEOUT_MS } from './connection';
import { cleanCaption, usePebbo } from './usePebbo';

const denied = (name: string) => () => {
  throw new DOMException('no', name);
};

async function wake() {
  const { result } = renderHook(() => usePebbo());
  await act(() => result.current.start());
  return result;
}

/** Starts to wake Pebbo without waiting for the end. */
async function begin() {
  const { result } = renderHook(() => usePebbo());
  await act(async () => void result.current.start());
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

describe('waking up', () => {
  test('is over only once the connection is really there', async () => {
    mockVoice({ connects: false });
    const pebbo = await begin();
    expect(pebbo.current.status).toBe('connecting');
    act(() => FakePeer.last.change('connected'));
    await waitFor(() => expect(pebbo.current.status).toBe('connected'));
  });

  test.each([
    ['the core does not answer', { offer: () => new Promise<Response>(() => undefined) }],
    ['the connection does not come about', { connects: false }],
  ])('gives up when %s', async (_, browser) => {
    vi.useFakeTimers();
    const track = mockVoice(browser);
    const pebbo = await begin();
    await act(() => vi.advanceTimersByTimeAsync(CONNECT_TIMEOUT_MS - 1000));
    expect(pebbo.current.status).toBe('connecting');
    await act(() => vi.advanceTimersByTimeAsync(1000));
    expect(pebbo.current).toMatchObject({ status: 'error', problem: 'unreachable' });
    expect(track.stopped).toBe(true);
    expect(FakePeer.last.closed).toBe(true);
  });

  test('says that Pebbo is unreachable, not lost, when the connection fails at the start', async () => {
    mockVoice({ connects: false });
    const pebbo = await begin();
    act(() => FakePeer.last.breakOff());
    await waitFor(() => expect(pebbo.current).toMatchObject({ status: 'error', problem: 'unreachable' }));
  });

  test('waits for the browser to ask about the microphone, and lets go of it when cancelled meanwhile', async () => {
    vi.useFakeTimers();
    let allow = () => undefined as void;
    const track = mockVoice({ microphone: () => new Promise<void>((resolve) => (allow = resolve)) });
    const pebbo = await begin();
    // Reading the question of the browser may take a while.
    await act(() => vi.advanceTimersByTimeAsync(CONNECT_TIMEOUT_MS * 4));
    expect(pebbo.current.status).toBe('connecting');
    act(() => pebbo.current.stop());
    expect(pebbo.current).toMatchObject({ status: 'idle', problem: undefined });

    await act(async () => allow());
    expect(track.stopped).toBe(true);
    expect(fetch).not.toHaveBeenCalled();
    expect(pebbo.current).toMatchObject({ status: 'idle', problem: undefined });
  });

  test('can be cancelled while the core is asked, and started again', async () => {
    let answer = (_: Response) => undefined as void;
    const first = mockVoice({ offer: () => new Promise<Response>((resolve) => (answer = resolve)) });
    const pebbo = await begin();
    const old = FakePeer.last;
    act(() => pebbo.current.stop());
    expect(first.stopped).toBe(true);
    expect(old.closed).toBe(true);

    mockVoice();
    await act(() => pebbo.current.start());
    // The late answer to the first attempt changes nothing.
    await act(async () => answer(new Response(null, { status: 502 })));
    expect(pebbo.current).toMatchObject({ status: 'connected', problem: undefined });
  });
});

test('captions hold the turns Pebbo took up and its sentences, and nothing else that was heard', async () => {
  mockVoice();
  const pebbo = await wake();
  says('user-transcription', { text: 'Zimtstern Vorrat', final: true });
  says('bot-tts-text', { text: 'Zimtstern Vorrat' });
  expect(pebbo.current).toMatchObject({ heard: '', says: '' });
  says('server-message', { type: 'heard', text: 'Wie viele Saturnringe gibt es?' });
  says('bot-llm-started');
  says('server-message', { type: 'says', text: 'Sieben' });
  says('server-message', { type: 'says', text: 'Hauptringe!' });
  expect(pebbo.current).toMatchObject({ heard: 'Wie viele Saturnringe gibt es?', says: 'Sieben Hauptringe!' });
  // The next turn takes the place of the last one, and its answer starts anew.
  says('server-message', { type: 'heard', text: 'Danke' });
  says('bot-llm-started');
  expect(pebbo.current).toMatchObject({ heard: 'Danke', says: '' });
});

test('a lost connection is a failure, and a muted microphone stays muted afterwards', async () => {
  mockVoice();
  const pebbo = await wake();
  says('server-message', { type: 'heard', text: 'Hallo' });
  expect(pebbo.current.heard).toBe('Hallo');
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
