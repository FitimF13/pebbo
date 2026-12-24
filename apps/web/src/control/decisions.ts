import { useCallback, useEffect, useRef, useState } from 'react';

/** Long enough to notice that the buttons now belong to something else. */
export const SETTLE_MS = 700;

export interface Decisions {
  /** Buttons that decide something do nothing while this is set. */
  locked: boolean;
  decide(action: () => Promise<unknown>): void;
}

/**
 * Guards requests that move up when the one before is decided. Without it, the second click of a
 * double click would decide the next request, which nobody has read yet.
 */
export function useDecisions(ids: readonly number[]): Decisions {
  const key = ids.join();
  const [shown, setShown] = useState(key);
  const [settling, setSettling] = useState(false);
  const [deciding, setDeciding] = useState(false);
  const running = useRef(false);
  if (key !== shown) {
    setShown(key);
    setSettling(true);
  }

  useEffect(() => {
    if (!settling) return;
    const timeout = window.setTimeout(() => setSettling(false), SETTLE_MS);
    return () => window.clearTimeout(timeout);
  }, [settling, shown]);

  const locked = deciding || settling;
  const decide = useCallback(
    (action: () => Promise<unknown>) => {
      if (locked || running.current) return;
      running.current = true;
      setDeciding(true);
      void action().finally(() => {
        running.current = false;
        setDeciding(false);
      });
    },
    [locked],
  );
  return { locked, decide };
}
