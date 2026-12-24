import { useEffect, useSyncExternalStore } from 'react';
import { usePreference, writePreference } from './preferences';

const QUERY = '(prefers-reduced-motion: reduce)';

function subscribe(listener: () => void): () => void {
  const query = window.matchMedia?.(QUERY);
  query?.addEventListener('change', listener);
  return () => query?.removeEventListener('change', listener);
}

export interface Motion {
  /** No blinking, swaying or pulsing. Every state still shows in the face, the light and the text. */
  reduced: boolean;
  /** The operating system asks for it, so it cannot be switched off here. */
  fromSystem: boolean;
}

export function useMotion(): Motion {
  const fromSystem = useSyncExternalStore(subscribe, () => window.matchMedia?.(QUERY).matches ?? false);
  const chosen = usePreference('motion') === 'reduced';
  return { reduced: fromSystem || chosen, fromSystem };
}

export function setReducedMotion(reduced: boolean): void {
  writePreference('motion', reduced ? 'reduced' : null);
}

/** Puts the choice on the document, where the style sheets stop all animations. */
export function useMotionAttribute(): void {
  const { reduced } = useMotion();
  useEffect(() => {
    document.documentElement.dataset.motion = reduced ? 'reduced' : 'full';
  }, [reduced]);
}
