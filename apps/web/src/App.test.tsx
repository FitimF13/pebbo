import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import { App } from './App';
import { setLanguage } from './i18n';
import { sectionOf } from './route';
import { mockCore } from './test/core';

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
  mockCore({ '/people': [{ id: 1, name: 'Alex', role: 'owner', voice_enabled: true, voice_samples: 3 }] });
  render(<App />);

  fireEvent.click(screen.getByRole('button', { name: 'Kontrollzentrum' }));
  await open(window.location.hash);
  expect(window.location.hash).toBe('#/control/people');
  expect(document.title).toBe('Personen · Pebbo');
  expect(document.activeElement).toBe(screen.getByRole('heading', { level: 1, name: 'Personen' }));
  // The face stays mounted for a running conversation but is out of the way.
  expect(screen.getAllByRole('main')).toHaveLength(1);
  expect(await screen.findByText('Stimme bekannt · 3 Proben')).toBeDefined();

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
  mockCore({ '/people': [{ id: 1, name: 'Alex', role: 'owner', voice_enabled: true, voice_samples: 3 }] });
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
