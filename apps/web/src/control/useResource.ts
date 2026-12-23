import { useCallback, useEffect, useRef, useState } from 'react';
import { useShell } from './shell';

export interface Resource<T> {
  /** Missing until the first successful read. Kept when a later read fails. */
  data: T | undefined;
  /** Why the latest read failed. */
  loadError: unknown;
  /** Why the latest action failed. Stays until the next action works or it is dismissed. */
  actionError: unknown;
  busy: boolean;
  reload(): Promise<void>;
  /** Carry out a change and read again. Returns whether it worked. */
  run(action: () => Promise<unknown>, done?: string): Promise<boolean>;
  dismiss(): void;
}

/** Reads something from the core, keeps it fresh and reports what went wrong. `read` must be stable. */
export function useResource<T>(read: () => Promise<T>, refreshMs?: number): Resource<T> {
  const { announce } = useShell();
  const [data, setData] = useState<T>();
  const [loadError, setLoadError] = useState<unknown>();
  const [actionError, setActionError] = useState<unknown>();
  const [pending, setPending] = useState(0);
  const started = useRef(0);
  const shown = useRef(0);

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
    if (error === undefined) setData(next);
    setLoadError(error);
  }, [read]);

  useEffect(() => {
    void reload();
    if (refreshMs === undefined) return;
    const interval = window.setInterval(() => void reload(), refreshMs);
    return () => window.clearInterval(interval);
  }, [reload, refreshMs]);

  const run = useCallback(
    async (action: () => Promise<unknown>, done?: string) => {
      let worked = true;
      setPending((count) => count + 1);
      try {
        await action();
        setActionError(undefined);
        if (done) announce(done);
      } catch (cause) {
        worked = false;
        setActionError(cause ?? new Error('Unknown error'));
      }
      await reload();
      setPending((count) => count - 1);
      return worked;
    },
    [announce, reload],
  );

  const dismiss = useCallback(() => setActionError(undefined), []);

  return { data, loadError, actionError, busy: pending > 0, reload, run, dismiss };
}
