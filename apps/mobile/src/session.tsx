import { createContext, useCallback, useContext } from 'react';
import type { AppClient } from './api/client';
import type { ErrorCode } from './errors';
import { useLatestStrings } from './i18n';
import type { Credentials } from './pairing';

/** The paired Pebbo the screens talk to. */
export interface Session {
  credentials: Credentials;
  client: AppClient;
  /** Whether the session still holds. False once this phone was removed, and while it is being unpaired. */
  active(): boolean;
  /**
   * Unpair on purpose, from the settings. Returns whether the core knows. If the session has ended
   * already, this does nothing and returns false.
   */
  unpair(): Promise<boolean>;
  /**
   * Which error it was, for `strings.errors`. If the core removed this phone, the app returns to
   * pairing. An answer that arrives after the session has ended changes nothing any more.
   */
  handle(error: unknown): ErrorCode;
  /** Have the screen reader say something from this session. Silent once it has ended. */
  announce(text: string): void;
}

export const SessionContext = createContext<Session | undefined>(undefined);

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error('useSession needs a paired phone.');
  return session;
}

/** Handle an error and have the screen reader say it. */
export function useReport(): (error: unknown) => ErrorCode {
  const { handle, announce } = useSession();
  const strings = useLatestStrings();
  return useCallback(
    (error) => {
      const code = handle(error);
      // The pairing screen says it if this phone was removed.
      if (code !== 'unpaired') announce(strings.current.errors[code]);
      return code;
    },
    [handle, announce, strings],
  );
}
