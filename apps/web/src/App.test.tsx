import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import { App } from './App';
import { setLanguage } from './i18n';
import { setReducedMotion } from './motion';
import { sectionOf } from './route';
import { button, mockCore, press } from './test/core';
import { FakePeer, mockVoice } from './test/voice';

async function open(hash: string) {
  await act(async () => {
    window.location.hash = hash;
    window.dispatchEvent(new HashChangeEvent('hashchange'));
  });
}

test('starts asleep with a button to wake Pebbo, in the language of the browser', () => {
  render(<App />);

  // jsdom's browser speaks American English.
  expect(screen.getByRole('button', { name: 'Wake Pebbo up' })).toBeDefined();
  expect(screen.getByRole('status').textContent).toContain('Pebbo is asleep');
  expect(screen.getByRole('img', { name: "Pebbo's face: asleep" })).toBeDefined();
  expect(document.documentElement.lang).toBe('en');
});

test('switches the language, says so to the browser and keeps the choice', () => {
  const { unmount } = render(<App />);

  const languages = screen.getByRole('group', { name: 'Language' });
  fireEvent.click(within(languages).getByRole('radio', { name: 'Deutsch' }));
  expect(screen.getByRole('button', { name: 'Pebbo aufwecken' })).toBeDefined();
  expect(screen.getByRole('status').textContent).toContain('Pebbo schläft');
  expect(document.documentElement.lang).toBe('de');
  expect(window.localStorage.getItem('pebbo.language')).toBe('de');

  unmount();
  render(<App />);
  expect((screen.getByRole('radio', { name: 'Deutsch' }) as HTMLInputElement).checked).toBe(true);
});

test('follows a language chosen in another window', () => {
  render(<App />);
  window.localStorage.setItem('pebbo.language', 'de');
  act(() => void window.dispatchEvent(new StorageEvent('storage', { key: 'pebbo.language' })));
  expect(screen.getByRole('button', { name: 'Pebbo aufwecken' })).toBeDefined();
});

test('the language switch works without storage', () => {
  vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
    throw new DOMException('denied', 'SecurityError');
  });
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
    throw new DOMException('denied', 'SecurityError');
  });
  render(<App />);
  fireEvent.click(screen.getByRole('radio', { name: 'Deutsch' }));
  expect(screen.getByRole('button', { name: 'Pebbo aufwecken' })).toBeDefined();
});

test('opens the control centre and gives the focus back afterwards', async () => {
  setLanguage('de');
  mockCore({ '/people': [{ id: 1, name: 'Alex', role: 'owner', voice_enabled: true, voice_samples: 3, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'control centre' }] });
  render(<App />);

  fireEvent.click(screen.getByRole('button', { name: 'Kontrollzentrum' }));
  await open(window.location.hash);
  expect(window.location.hash).toBe('#/control/people');
  expect(document.title).toBe('Personen · Pebbo');
  expect(document.activeElement).toBe(screen.getByRole('heading', { level: 1, name: 'Personen' }));
  // The face stays mounted for a running conversation but is out of the way.
  expect(screen.getAllByRole('main')).toHaveLength(1);
  expect(await screen.findByText(/^Stimme bekannt · 3 Proben/)).toBeDefined();

  await open('#/');
  expect(document.title).toBe('Pebbo');
  expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Kontrollzentrum' }));
});

test('every address leads somewhere', () => {
  expect(sectionOf('')).toBeUndefined();
  expect(sectionOf('#/')).toBeUndefined();
  expect(sectionOf('#/control/calendar')).toBe('calendar');
  expect(sectionOf('#/control')).toBe('people');
  expect(sectionOf('#/control/nonsense')).toBe('people');
  // The address of older guides and bookmarks.
  expect(sectionOf('#/kontrollzentrum')).toBe('people');
});

test('less motion is a switch, and the wish of the system wins', async () => {
  mockCore({ '/people': [{ id: 1, name: 'Alex', role: 'owner', voice_enabled: true, voice_samples: 3, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'control centre' }] });
  setLanguage('en');
  await open('#/control/people');
  const first = render(<App />);
  await screen.findByText('Alex');
  expect(document.documentElement.dataset.motion).toBe('full');
  fireEvent.click(screen.getByRole('switch', { name: 'Less motion' }));
  expect(document.documentElement.dataset.motion).toBe('reduced');
  fireEvent.click(screen.getByRole('switch', { name: 'Less motion' }));
  expect(document.documentElement.dataset.motion).toBe('full');
  first.unmount();

  vi.stubGlobal('matchMedia', () => ({ matches: true, addEventListener: () => undefined, removeEventListener: () => undefined }));
  render(<App />);
  await screen.findByText('Alex');
  expect(document.documentElement.dataset.motion).toBe('reduced');
  expect((screen.getByRole('switch', { name: 'Less motion' }) as HTMLInputElement).disabled).toBe(true);
});

test('a whole conversation: wake, talk, mute, break off, wake again and sleep', async () => {
  setLanguage('de');
  const first = mockVoice();
  const core = mockCore({ '/people': [{ id: 1, name: 'Alex', role: 'owner', voice_enabled: true, voice_samples: 3, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'control centre' }] });
  const { container } = render(<App />);
  const hears = (type: string, data?: object) => act(() => FakePeer.last.message(type, data));
  const wakes = (state: 'awake' | 'asleep') => hears('server-message', { type: 'wake', state });
  const mode = () => container.querySelector('.stage')?.getAttribute('data-mode');
  const title = () => container.querySelector('.status-title')?.textContent;
  /** What a screen reader says by itself. */
  const said = () => container.querySelector(':scope > .visually-hidden')?.textContent;
  const talking = 'Verbunden. Das Mikrofon ist an.';

  press('Pebbo aufwecken');
  expect(mode()).toBe('waking');
  expect(said()).toBe('Einen Moment. Erlaube das Mikrofon, falls dein Browser fragt.');
  await waitFor(() => expect(mode()).toBe('dozing'));
  expect(title()).toBe('Sag «Hey Pebbo»');
  expect(said()).toBe(talking);

  wakes('awake');
  expect(mode()).toBe('idle');
  hears('user-started-speaking');
  expect(mode()).toBe('listening');
  hears('user-stopped-speaking');
  hears('server-message', { type: 'phase', phase: 'transcript' });
  hears('server-message', { type: 'heard', text: 'Wie trinke ich meinen Kaffee?' });
  hears('bot-llm-started');
  expect(mode()).toBe('thinking');
  hears('server-message', { type: 'phase', phase: 'llm-text' });
  hears('bot-started-speaking');
  hears('server-message', { type: 'says', text: 'Ohne Zucker!' });
  expect(mode()).toBe('speaking');
  const captions = () => screen.getByRole('region', { name: 'Untertitel' }).textContent;
  expect(captions()).toBe('Du: Wie trinke ich meinen Kaffee?Pebbo: Ohne Zucker!');
  hears('bot-stopped-speaking');
  expect(mode()).toBe('idle');
  // What the microphone heard of something Pebbo said to one person. The core sends none of
  // it, and the app would show none of it: its face follows the states, its captions do not.
  hears('bot-started-speaking');
  expect(mode()).toBe('speaking');
  hears('user-started-speaking');
  hears('user-transcription', { text: 'Zimtstern Vor', final: false });
  hears('user-transcription', { text: 'Zimtstern Vorrat', final: true });
  hears('bot-tts-text', { text: 'Zimtstern Vorrat' });
  hears('bot-output', { text: 'Zimtstern Vorrat', spoken: true, aggregated_by: 'sentence' });
  hears('user-stopped-speaking');
  hears('bot-stopped-speaking');
  expect(mode()).toBe('idle');
  expect(captions()).toBe('Du: Wie trinke ich meinen Kaffee?Pebbo: Ohne Zucker!');
  expect(container.textContent).not.toContain('Zimtstern');
  // Something that was not meant for Pebbo
  hears('bot-llm-started');
  hears('server-message', { type: 'emotion', emotion: 'ignore' });
  expect(mode()).toBe('idle');
  // All of that could be seen and heard, so none of it was read out.
  expect(said()).toBe(talking);

  // The conversation goes on in the control centre, where it can be muted too.
  await open('#/control/people');
  await screen.findByText(/^Stimme bekannt · 3 Proben/);
  press('Stummschalten');
  expect(first.enabled).toBe(false);
  expect(button('Stummschalten').getAttribute('aria-pressed')).toBe('true');
  expect(said()).toBe('Das Mikrofon ist aus.');
  act(() => FakePeer.last.breakOff());
  expect(first.stopped).toBe(true);
  expect(said()).toMatch(/^Die Verbindung ist weg/);
  expect(screen.queryByRole('button', { name: 'Stummschalten' })).toBeNull();
  // The button is gone, so the focus is on the way back to Pebbo.
  expect(document.activeElement).toBe(screen.getByRole('link', { name: /Zurück zu Pebbo/ }));

  await open('#/');
  expect(mode()).toBe('failed');
  // Muted before, so still muted: nobody expects to be heard again.
  press('Nochmal versuchen');
  await waitFor(() => expect(mode()).toBe('muted'));
  expect(FakePeer.last.sending).toEqual([false]);
  press('Stummschalten');
  expect(mode()).toBe('dozing');

  press('Schlafen legen');
  expect(mode()).toBe('asleep');
  expect(document.activeElement).toBe(button('Pebbo aufwecken'));
  expect(core.calls.every((call) => call.method === 'GET')).toBe(true);
});

async function conversationWithAudio(view: 'stage' | 'control centre') {
  setLanguage('en');
  mockVoice();
  mockCore({ '/people': [{ id: 1, name: 'Alex', role: 'owner', voice_enabled: false, voice_samples: 0, voice_status: 'off', voice_agreed_at: null, voice_agreed_via: null }] });
  const { container } = render(<App />);
  press('Wake Pebbo up');
  await waitFor(() => expect(container.querySelector('.stage')?.getAttribute('data-mode')).toBe('dozing'));
  if (view === 'control centre') {
    await open('#/control/people');
    await screen.findByText('Alex');
  }

  vi.useFakeTimers();
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
  const stream = {} as MediaStream;
  let amplitude = 0;
  vi.stubGlobal('AudioContext', class {
    createMediaStreamSource(source: MediaStream) {
      expect(source).toBe(stream);
      return { connect: () => undefined };
    }
    createAnalyser() {
      return {
        fftSize: 0,
        getByteTimeDomainData(samples: Uint8Array) {
          for (let i = 0; i < samples.length; i++) samples[i] = 128 + (i % 2 === 0 ? amplitude : -amplitude);
        },
      };
    }
    async close() {}
  });

  const peer = FakePeer.last;
  const message = (type: string, data?: object) => act(() => peer.message(type, data));
  message('server-message', { type: 'wake', state: 'awake' });
  act(() => peer.ontrack({ streams: [stream] }));
  const face = view === 'stage' ? '.robot .face' : '.rail-pebbo .face';
  const mouth = () => container.querySelector(`${face} .mouth`)!;
  return {
    message,
    block(ms: number, sampleAmplitude: number) {
      amplitude = sampleAmplitude;
      act(() => vi.advanceTimersByTime(ms));
    },
    mouth,
    showsSpeech: () => mouth().getAttribute('data-speaking') === 'true',
    mouthShape: () => mouth().getAttribute('d')!,
    bodyLevel: () => container.querySelector<SVGElement>('.robot')!.style.getPropertyValue('--level'),
    mode: () => container.querySelector('.stage')?.getAttribute('data-mode'),
    peer,
  };
}

test.each(['stage', 'control centre'] as const)('the mouth follows the last audio blocks on the %s', async (view) => {
  const { message, block, showsSpeech, mode, mouthShape } = await conversationWithAudio(view);
  message('bot-started-speaking');
  block(32, 24);
  expect(showsSpeech()).toBe(true);
  const loud = mouthShape();

  message('bot-stopped-speaking');
  expect(mode()).toBe('idle');
  block(110, 12);
  expect(showsSpeech(), 'the last received syllable still moves the mouth').toBe(true);
  expect(mouthShape()).not.toBe(loud);

  block(32, 0);
  expect(showsSpeech()).toBe(true);
  block(140, 0);
  expect(showsSpeech()).toBe(false);
});

test('the mouth follows received audio with the mic muted, and a late stop cannot extend the tail', async () => {
  const { message, block, showsSpeech, mouthShape } = await conversationWithAudio('stage');
  message('bot-started-speaking');
  press('Mute');
  block(32, 20);
  expect(showsSpeech()).toBe(true);
  message('bot-stopped-speaking');
  block(110, 20);
  expect(showsSpeech()).toBe(true);
  message('bot-stopped-speaking');
  block(140, 20);
  expect(showsSpeech()).toBe(false);
  const rest = mouthShape();
  block(32, 30);
  expect(mouthShape()).toBe(rest);
});

/** Distance between the two cubic lips at the centre, in SVG units. */
function mouthOpening(path: string): number {
  const [, upper, lower] = path.split('C');
  const middle = (lip: string) => {
    const [, firstY, , secondY] = lip.match(/-?\d+(?:\.\d+)?/g)!.map(Number);
    return (firstY! + secondY!) * 3 / 8;
  };
  // The contributions from the endpoints cancel because both lips share the corners.
  return middle(lower!) - middle(upper!);
}

test('a happy mouth nearly closes between syllables and keeps the path for the expression transition', async () => {
  const { message, block, mouth, mouthShape } = await conversationWithAudio('stage');
  message('server-message', { type: 'emotion', emotion: 'happy' });
  message('bot-started-speaking');
  block(32, 12);
  const path = mouth();
  expect(mouthOpening(mouthShape())).toBeGreaterThan(6);

  block(32, 0);
  expect(mouthOpening(mouthShape())).toBe(6);
  block(32, 20);
  expect(mouthOpening(mouthShape())).toBeGreaterThan(6);

  message('bot-stopped-speaking');
  block(32, 0);
  expect(mouthOpening(mouthShape())).toBe(6);
  block(218, 0);
  expect(mouthOpening(mouthShape())).toBe(19.5);
  expect(mouth()).toBe(path);
});

test('the mouth threshold leaves the quiet level for the head and light ring', async () => {
  const { message, block, mouthShape, bodyLevel } = await conversationWithAudio('stage');
  message('bot-started-speaking');
  block(32, 10);
  expect(bodyLevel()).toBe('0.39');
  block(32, 1);
  expect(bodyLevel()).toBe('0.04');
  block(32, 0);
  block(32, 2);
  expect(mouthOpening(mouthShape())).toBeGreaterThan(6);
  block(32, 1);
  expect(mouthOpening(mouthShape())).toBe(6);
  expect(bodyLevel()).toBe('0.08');
});

test.each([false, true])('an interruption cuts off the mouth, even with queued audio (already stopped: %s)', async (stopped) => {
  const { message, block, showsSpeech, mode } = await conversationWithAudio('stage');
  message('bot-started-speaking');
  block(32, 24);
  if (stopped) message('bot-stopped-speaking');
  expect(showsSpeech()).toBe(true);

  message('bot-interrupted');
  expect(showsSpeech()).toBe(false);
  expect(mode()).toBe(stopped ? 'idle' : 'speaking');
  message('bot-stopped-speaking');
  block(110, 20);
  expect(showsSpeech()).toBe(false);

  message('bot-started-speaking');
  block(32, 24);
  expect(showsSpeech()).toBe(true);
});

test('sleep and connection loss close the mouth immediately', async () => {
  const { message, block, showsSpeech, peer } = await conversationWithAudio('stage');
  message('bot-started-speaking');
  block(32, 24);
  expect(showsSpeech()).toBe(true);
  message('server-message', { type: 'wake', state: 'asleep' });
  expect(showsSpeech()).toBe(false);
  message('bot-stopped-speaking');
  block(32, 20);
  expect(showsSpeech()).toBe(false);

  message('server-message', { type: 'wake', state: 'awake' });
  message('bot-started-speaking');
  block(32, 24);
  message('bot-stopped-speaking');
  expect(showsSpeech()).toBe(true);
  act(() => peer.breakOff());
  expect(showsSpeech()).toBe(false);
});

test('less motion keeps a still speaking face and skips the audio tail', async () => {
  const { message, block, showsSpeech, mouthShape } = await conversationWithAudio('stage');
  act(() => setReducedMotion(true));
  message('bot-started-speaking');
  expect(showsSpeech()).toBe(true);
  const speaking = mouthShape();
  for (const amplitude of [0, 12, 24]) {
    block(32, amplitude);
    expect(mouthShape()).toBe(speaking);
  }
  message('bot-stopped-speaking');
  expect(showsSpeech()).toBe(false);
  block(110, 20);
  expect(showsSpeech()).toBe(false);
});

const OWNER = { id: 1, name: 'Alex', role: 'owner', voice_enabled: true, voice_samples: 3, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'control centre' };
const NOTES = {
  de: ['Gilt für diese Oberfläche. Pebbo selbst hört und spricht Deutsch.', 'Applies to this interface. Pebbo itself listens and speaks in German.'],
  en: ['Gilt für diese Oberfläche. Pebbo selbst hört und spricht Englisch.', 'Applies to this interface. Pebbo itself listens and speaks in English.'],
  none: ['Gilt für diese Oberfläche.', 'Applies to this interface.'],
};
const note = () => document.querySelector('.rail-note')?.textContent?.trim();

test.each([
  ['speaks German', { status: 'ok', version: '1', language: 'de' }, NOTES.de],
  ['speaks English', { status: 'ok', version: '1', language: 'en' }, NOTES.en],
  ['is older and does not say it', { status: 'ok', version: '1' }, NOTES.none],
  ['names a language this page does not know', { status: 'ok', version: '1', language: 'fr' }, NOTES.none],
  ['answers something else', null, NOTES.none],
])('the language switch says in both languages what a core speaks that %s', async (_, health, [german, english]) => {
  setLanguage('de');
  const asked = vi.fn(() => Response.json(health));
  mockCore({ '/people': [OWNER], '/health': asked });
  render(<App />);
  await open('#/control/people');
  await waitFor(() => expect(note()).toBe(german));
  act(() => setLanguage('en'));
  expect(note()).toBe(english);
  expect(asked).toHaveBeenCalled();
});

test('follows a core that restarts in another language, and names none while it is away', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  setLanguage('en');
  let health = () => Response.json({ status: 'ok', version: '1', language: 'de' });
  mockCore({ '/people': [OWNER], '/health': () => health() });
  render(<App />);
  await open('#/control/people');
  await waitFor(() => expect(note()).toBe(NOTES.de[1]));
  health = () => {
    throw new TypeError('Failed to fetch');
  };
  await act(() => vi.advanceTimersByTimeAsync(4000));
  expect(note()).toBe(NOTES.none[1]);
  health = () => Response.json({ status: 'ok', version: '2', language: 'en' });
  await act(() => vi.advanceTimersByTimeAsync(4000));
  expect(note()).toBe(NOTES.en[1]);
});

test('asks for the language again when a conversation begins, so the captions get the right mark', async () => {
  setLanguage('de');
  mockVoice();
  let language = 'de';
  mockCore({ '/health': () => Response.json({ status: 'ok', version: '1', language }) });
  render(<App />);
  await act(async () => undefined);
  language = 'en';
  await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Pebbo aufwecken' })));
  await screen.findByRole('button', { name: 'Stummschalten' });
  act(() => FakePeer.last.message('server-message', { type: 'says', text: 'Good morning.' }));
  await waitFor(() => expect(screen.getByText('Good morning.').lang).toBe('en'));
});
