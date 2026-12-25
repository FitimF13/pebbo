/** Asking Pebbo the same question again and again while the app is open. */
import { useCallback, useEffect, useMemo, useRef } from 'react';
import { AppState } from 'react-native';

export const POLL_MS = 15_000;

/** Ask at once and every few seconds while the app is in the foreground, and at once when it comes back. */
export function usePolling(ask: () => Promise<void>): void {
  useEffect(() => {
    let timer: ReturnType<typeof setInterval> | undefined;
    const start = () => {
      void ask();
      timer ??= setInterval(() => void ask(), POLL_MS);
    };
    const stop = () => {
      if (timer) clearInterval(timer);
      timer = undefined;
    };
    if (AppState.currentState === 'active') start();
    const subscription = AppState.addEventListener('change', (state) => (state === 'active' ? start() : stop()));
    return () => {
      stop();
      subscription.remove();
    };
  }, [ask]);
}

/** Do something each time someone comes back to the app. Returns how to stop that. */
export function onReturn(action: () => void): () => void {
  const subscription = AppState.addEventListener('change', (state) => {
    if (state === 'active') action();
  });
  return () => subscription.remove();
}

/**
 * Coming back to the app asks again at once, so answers can overtake each other. `question()` is
 * called with each question and returns whether its result counts: not if a newer question has its
 * own already, and not after the session has ended.
 */
export function useNewestAnswer(active: () => boolean) {
  const asked = useRef(0);
  const answered = useRef(0);
  const question = useCallback(() => {
    const number = (asked.current += 1);
    return () => {
      if (!active() || number < answered.current) return false;
      answered.current = number;
      return true;
    };
  }, [active]);
  /** Something changed: no question asked until now can know of it. */
  const outdate = useCallback(() => {
    answered.current = asked.current + 1;
  }, []);
  return useMemo(() => ({ question, outdate }), [question, outdate]);
}
