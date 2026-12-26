import { createContext, useCallback, useContext } from 'react';
import type { PersonInfo, Role } from '@pebbo/contracts';
import type { DataClient } from './api/client';
import type { ErrorCode } from './errors';
import { useLatestStrings } from './i18n';
import type { Away } from './relay/away';

/** The pairing of this phone, for the settings. */
export interface Pairing {
  address: string;
  role: Role;
  phoneName: string;
  /** The way over the relay, and whether the person agreed to it. */
  away: Away;
  /** Ask the core for its version, which also shows that it can be reached. */
  version(): Promise<string>;
  /**
   * Unpair on purpose. The app then says what became of it. If the session has ended already, this
   * does nothing.
   */
  unpair(): Promise<void>;
}

/** The Pebbo the screens talk to: the paired one, or the made-up one of the demo. */
export type Session = SharedSession &
  ({ pairing: Pairing; demo?: undefined } | { demo: { leave(): void }; pairing?: undefined });

interface SharedSession {
  person: Pick<PersonInfo, 'id' | 'name'>;
  client: DataClient;
  /** Whether the session still holds. False once this phone was refused or shows another Pebbo, and while it is being unpaired. */
  active(): boolean;
  /**
   * Which error it was, for `strings.errors`. If the core refuses this phone, the app keeps
   * the access and asks the person what to do. If it ended the pairing itself, away from home, the
   * app deletes the access and says so. An answer that arrives after the session has ended changes nothing any more.
   */
  handle(error: unknown): ErrorCode;
  /** Have the screen reader say something from this session. Silent once it has ended. */
  announce(text: string): void;
}

export const SessionContext = createContext<Session | undefined>(undefined);

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error('useSession needs a paired phone or the demo.');
  return session;
}

/** Handle an error and have the screen reader say it. */
export function useReport(): (error: unknown) => ErrorCode {
  const { handle, announce } = useSession();
  const strings = useLatestStrings();
  return useCallback(
    (error) => {
      const code = handle(error);
      // The screen about the refusal or the end says it.
      if (code !== 'unpaired' && code !== 'ended') announce(strings.current.errors[code]);
      return code;
    },
    [handle, announce, strings],
  );
}
