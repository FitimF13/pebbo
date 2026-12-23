/** What jsdom lacks and what every test starts from: a clean page without stored preferences. */
import { cleanup } from '@testing-library/react';
import { afterEach, vi } from 'vitest';
import { writePreference } from '../preferences';

// jsdom knows <dialog> but cannot open it. This covers what the control centre uses.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
  this.querySelector<HTMLElement>('[autofocus], button')?.focus();
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
  this.dispatchEvent(new Event('close'));
};
window.scrollTo = () => undefined;

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  writePreference('language', null);
  writePreference('motion', null);
  window.history.replaceState(null, '', '/');
});
