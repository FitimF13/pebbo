import { useCallback, useEffect, useRef, useState } from 'react';
import { useShell } from './shell';

export type Run = <R>(action: () => Promise<R>, done?: string | ((result: R) => string)) => Promise<boolean>;

export interface Resource<T> {
  /** Missing until the first successful read. Kept when a later read fails. */
  data: T | undefined;
  /** Why the latest read failed. */
  loadError: unknown;
  /** Why the latest action failed. Stays until the next action works or it is dismissed. */
  actionError: unknown;
  busy: boolean;
  reload(): Promise<void>;
  /** Carry out a change, say what came of it and read again. Returns whether it worked. */
  run: Run;
  dismiss(): void;
}

/** Reads something from the core, keeps it fresh and reports what went wrong. `read` must be stable. */
export function useResource<T>(read: () => Promise<T>, refreshMs?: number): Resource<T> {
  const { announce, holdFocus } = useShell();
  const [data, setData] = useState<T>();
  const [loadError, setLoadError] = useState<unknown>();
  const [actionError, setActionError] = useState<unknown>();
  const [pending, setPending] = useState(0);
  const started = useRef(0);
  const shown = useRef(0);
  /** Where the failed action was started. */
  const failedAt = useRef<Element | null>(null);

  const reload = useCallback(async () => {
    const ticket = ++started.current;
    let next: T | undefined;
    let error: unknown;
    try {
      next = await read();
    } catch (cause) {
      error = cause ?? new Error('Unknown error');
    }
    // A slow old answer must not replace a newer one.
    if (ticket < shown.current) return;
    shown.current = ticket;
    // Also when nobody asked for it: a button to try again or an entry can go with the old state.
    const settleFocus = holdFocus({ onlyIfGone: true });
    if (error === undefined) setData(next);
    setLoadError(error);
    settleFocus();
  }, [holdFocus, read]);

  useEffect(() => {
    void reload();
    if (refreshMs === undefined) return;
    const interval = window.setInterval(() => void reload(), refreshMs);
    return () => window.clearInterval(interval);
  }, [reload, refreshMs]);

  const run: Run = useCallback(
    async (action, done) => {
      let worked = true;
      const startedAt = document.activeElement;
      const settleFocus = holdFocus();
      setPending((count) => count + 1);
      try {
        const result = await action();
        setActionError(undefined);
        if (done) announce(typeof done === 'string' ? done : done(result));
      } catch (cause) {
        worked = false;
        failedAt.current = startedAt;
        // What worked before must neither cover the reason nor seem to belong to this action.
        announce('');
        setActionError(cause ?? new Error('Unknown error'));
      }
      await reload();
      setPending((count) => count - 1);
      settleFocus();
      return worked;
    },
    [announce, holdFocus, reload],
  );

  // The button to close the message goes with it. Work goes on where the action failed.
  const dismiss = useCallback(() => {
    const origin = failedAt.current;
    const settleFocus = holdFocus({ from: origin?.isConnected && origin !== document.body ? origin : undefined });
    setActionError(undefined);
    settleFocus();
  }, [holdFocus]);

  return { data, loadError, actionError, busy: pending > 0, reload, run, dismiss };
}
