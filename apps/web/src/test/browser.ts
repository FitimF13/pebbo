/** What jsdom lacks and what every test starts from: a clean page without stored preferences. */
import { cleanup } from '@testing-library/react';
import { afterEach, vi } from 'vitest';
import { writePreference } from '../preferences';

// jsdom knows <dialog> but cannot open it. This covers what the control centre uses.
const openers = new WeakMap<HTMLDialogElement, Element | null>();
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  openers.set(this, document.activeElement);
  this.open = true;
  this.querySelector<HTMLElement>('[autofocus], button')?.focus();
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
  // Like a browser: the focus goes back to where it was, and the event comes later.
  const opener = openers.get(this);
  if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
  queueMicrotask(() => this.dispatchEvent(new Event('close')));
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
