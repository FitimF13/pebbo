/** What jsdom lacks and what every test starts from: a clean page without stored preferences. */
import { cleanup } from '@testing-library/react';
import { afterEach, vi } from 'vitest';
import { writePreference } from '../preferences';

/** Adds what the control centre uses of <dialog>, which jsdom knows but cannot open. */
function addDialogs() {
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
}

// Tests of the development server run in Node (`@vitest-environment node`), without a page.
if (typeof window !== 'undefined') {
  addDialogs();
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
}
