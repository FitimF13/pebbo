import { act, fireEvent, render, screen } from '@testing-library/react';
import { createRef } from 'react';
import { describe, expect, test, vi } from 'vitest';
import { Announcer } from './Announcer';
import type { Mode } from './face/expressions';
import { MESSAGES, setLanguage } from './i18n';
import { SpokenLanguage } from './spoken';
import { setReducedMotion } from './motion';
import { Stage } from './Stage';
import { pebboWith } from './test/voice';
import type { VoiceProblem } from './voice/problems';
import type { Pebbo } from './voice/usePebbo';

const view = (pebbo: Pebbo) => (
  <>
    <Stage pebbo={pebbo} hidden={false} onOpenControl={() => undefined} controlButton={createRef()} />
    <Announcer pebbo={pebbo} />
  </>
);

const PEBBOS: Record<Exclude<Mode, 'failed'>, Pebbo> = {
  asleep: pebboWith(),
  waking: pebboWith({ status: 'connecting' }),
  dozing: pebboWith({ status: 'connected' }),
  idle: pebboWith({ status: 'connected', state: { awake: true } }),
  listening: pebboWith({ status: 'connected', state: { awake: true, userSpeaking: true } }),
  thinking: pebboWith({ status: 'connected', state: { awake: true, thinking: true } }),
  speaking: pebboWith({ status: 'connected', state: { awake: true, botSpeaking: true } }),
  muted: pebboWith({ status: 'connected', muted: true, state: { awake: true } }),
};

describe.each(['de', 'en'] as const)('in %s', (language) => {
  const { face } = MESSAGES[language];

  test.each(Object.keys(PEBBOS) as (keyof typeof PEBBOS)[])('%s has its own text and face', (mode) => {
    setLanguage(language);
    const { container } = render(view(PEBBOS[mode]));
    expect(container.querySelector('.status-title')?.textContent).toBe(face.modes[mode].title);
    expect(container.querySelector('.stage')?.getAttribute('data-mode')).toBe(mode);
    expect(screen.getByRole('img', { name: new RegExp(`^${face.image('')}`) })).toBeDefined();
  });

  test.each(Object.keys(face.problems) as VoiceProblem[])('a failure says why and what to do: %s', (problem) => {
    setLanguage(language);
    const pebbo = pebboWith({ status: 'error', problem });
    render(view(pebbo));
    const { title, hint } = face.problems[problem];
    expect(screen.getByRole('alert').textContent).toBe(`${title}. ${hint}`);
    fireEvent.click(screen.getByRole('button', { name: face.retry }));
    expect(pebbo.start).toHaveBeenCalledOnce();
  });
});

test('nothing is read out while people and Pebbo talk, because the microphone hears it', () => {
  setLanguage('en');
  const { rerender } = render(view(PEBBOS.dozing));
  const announced = () => screen.getByRole('status').textContent;
  expect(announced()).toBe('Connected. The microphone is on.');
  for (const mode of ['idle', 'listening', 'thinking', 'speaking', 'dozing'] as const) {
    rerender(view(PEBBOS[mode]));
    expect(announced(), mode).toBe('Connected. The microphone is on.');
    expect(screen.getByRole('alert').textContent).toBe('');
  }
  rerender(view(PEBBOS.muted));
  expect(announced()).toBe('The microphone is off.');
});

test('waking up can be cancelled', () => {
  setLanguage('en');
  const { rerender } = render(view(PEBBOS.waking));
  const cancel = screen.getByRole('button', { name: 'Cancel' });
  cancel.focus();
  fireEvent.click(cancel);
  expect(PEBBOS.waking.stop).toHaveBeenCalledOnce();
  rerender(view(PEBBOS.asleep));
  expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Wake Pebbo up' }));
});

test('waking and muting keep the keyboard focus', () => {
  setLanguage('en');
  const { rerender } = render(view(PEBBOS.asleep));
  const main = screen.getByRole('button', { name: 'Wake Pebbo up' });
  main.focus();
  fireEvent.click(main);
  expect(PEBBOS.asleep.start).toHaveBeenCalledOnce();

  rerender(view(PEBBOS.waking));
  fireEvent.click(screen.getByRole('button', { name: 'Waking up …' }));
  expect(PEBBOS.waking.start).not.toHaveBeenCalled();

  rerender(view(PEBBOS.idle));
  const mute = screen.getByRole('button', { name: 'Mute' });
  expect(document.activeElement).toBe(mute);
  expect(mute.getAttribute('aria-pressed')).toBe('false');
  fireEvent.click(mute);
  expect(PEBBOS.idle.toggleMute).toHaveBeenCalledOnce();

  rerender(view(PEBBOS.muted));
  expect(screen.getByRole('button', { name: 'Mute', pressed: true })).toBe(mute);
  const sleep = screen.getByRole('button', { name: 'Put to sleep' });
  sleep.focus();
  fireEvent.click(sleep);
  expect(PEBBOS.muted.stop).toHaveBeenCalledOnce();
  rerender(view(PEBBOS.asleep));
  expect(document.activeElement).toBe(mute);
});

test('when the conversation breaks off, the keyboard focus moves to the button that starts it again', () => {
  setLanguage('en');
  const { rerender } = render(view(PEBBOS.idle));
  screen.getByRole('button', { name: 'Put to sleep' }).focus();
  rerender(view(pebboWith({ status: 'error', problem: 'lost' })));
  expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Try again' }));

  // It never takes the focus away from something else.
  rerender(view(PEBBOS.idle));
  const language = screen.getByRole('radio', { name: 'Deutsch' });
  language.focus();
  rerender(view(pebboWith({ status: 'error', problem: 'lost' })));
  expect(document.activeElement).toBe(language);
});

test.each([
  ['de', 'de', 'de'],
  ['de', 'en', 'de'],
  ['en', 'de', 'en'],
  ['en', 'en', 'en'],
  [undefined, 'de', ''],
  [undefined, 'en', ''],
] as const)('captions of a core that speaks %s are marked for screen readers on a page in %s', (spoken, page, mark) => {
  setLanguage(page);
  render(<SpokenLanguage value={spoken}>{view(pebboWith({ status: 'connected', heard: 'Hm?', says: 'Hallo!' }))}</SpokenLanguage>);
  for (const words of ['Hm?', 'Hallo!']) expect(screen.getByText(words).getAttribute('lang')).toBe(mark);
});

test('captions are marked as German for screen readers', () => {
  setLanguage('en');
  render(
    <SpokenLanguage value="de">
      {view(pebboWith({ status: 'connected', heard: 'Wie trinke ich meinen Kaffee?', says: 'Ohne Zucker!' }))}
    </SpokenLanguage>,
  );
  const captions = screen.getByRole('region', { name: 'Captions' });
  expect(captions.textContent).toBe('You: Wie trinke ich meinen Kaffee?Pebbo: Ohne Zucker!');
  expect(screen.getByText('Ohne Zucker!').lang).toBe('de');
});

test('the face blinks and looks around, but stands still with less motion', () => {
  vi.useFakeTimers();
  setLanguage('en');
  const lively = render(view(PEBBOS.idle));
  expect(vi.getTimerCount()).toBeGreaterThan(0);
  lively.unmount();
  expect(vi.getTimerCount()).toBe(0);

  setReducedMotion(true);
  const { container } = render(view(PEBBOS.idle));
  const before = container.querySelector('.face')!.innerHTML;
  expect(vi.getTimerCount()).toBe(0);
  vi.advanceTimersByTime(60_000);
  expect(container.querySelector('.face')!.innerHTML).toBe(before);
});

test('with less motion, Pebbo stands still while it speaks, however loud it is', () => {
  setLanguage('en');
  const speaking = (level: number) => view(pebboWith({ status: 'connected', level, state: { awake: true, botSpeaking: true } }));
  const robot = () => container.querySelector('.robot')!.outerHTML;
  const { container, rerender } = render(speaking(0.1));
  const quiet = robot();
  rerender(speaking(0.9));
  expect(robot()).not.toBe(quiet);

  act(() => setReducedMotion(true));
  const still = robot();
  // It still looks different from a Pebbo that says nothing.
  expect(container.querySelector<SVGElement>('.robot')!.style.getPropertyValue('--level')).toBe('0.50');
  for (const level of [0, 0.3, 1]) {
    rerender(speaking(level));
    expect(robot(), String(level)).toBe(still);
  }
});
