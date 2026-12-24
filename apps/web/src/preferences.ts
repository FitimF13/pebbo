import { useSyncExternalStore } from 'react';

/** Display preferences of this browser. They hold no personal data and never leave it. */
export type PreferenceKey = 'language' | 'motion';

const PREFIX = 'pebbo.';
const listeners = new Set<() => void>();
/** Used when the browser blocks storage, so a switch still works until the page is closed. */
const fallback = new Map<PreferenceKey, string>();

export function readPreference(key: PreferenceKey): string | null {
  try {
    return window.localStorage.getItem(PREFIX + key) ?? fallback.get(key) ?? null;
  } catch {
    return fallback.get(key) ?? null;
  }
}

/** Store a preference, or go back to the default with `null`. Every open Pebbo page follows. */
export function writePreference(key: PreferenceKey, value: string | null): void {
  fallback.delete(key);
  try {
    if (value === null) window.localStorage.removeItem(PREFIX + key);
    else window.localStorage.setItem(PREFIX + key, value);
  } catch {
    if (value !== null) fallback.set(key, value);
  }
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  window.addEventListener('storage', listener);
  return () => {
    listeners.delete(listener);
    window.removeEventListener('storage', listener);
  };
}

export function usePreference(key: PreferenceKey): string | null {
  return useSyncExternalStore(subscribe, () => readPreference(key));
}
