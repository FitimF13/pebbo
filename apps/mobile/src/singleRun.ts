import { useCallback, useRef, useState } from 'react';

export interface SingleRun<T> {
  /** Start the task, or get the run that is already under way. */
  run(): Promise<T>;
  /** Wait for a run that is under way, if there is one. */
  settled(): Promise<void>;
  running: boolean;
}

/** Runs a task that asks the core one at a time, however often someone taps or comes back to the screen. */
export function useSingleRun<T>(task: () => Promise<T>): SingleRun<T> {
  const [running, setRunning] = useState(false);
  const current = useRef<Promise<T> | undefined>(undefined);

  const run = useCallback(() => {
    current.current ??= (async () => {
      setRunning(true);
      try {
        return await task();
      } finally {
        current.current = undefined;
        setRunning(false);
      }
    })();
    return current.current;
  }, [task]);

  const settled = useCallback(async () => {
    await current.current;
  }, []);

  return { run, settled, running };
}
