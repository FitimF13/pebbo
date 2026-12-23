import { createContext, useContext } from 'react';
import type { AppClient } from './api/client';
import type { ErrorCode } from './errors';
import type { Credentials } from './pairing';

/** The paired Pebbo the screens talk to. */
export interface Session {
  credentials: Credentials;
  client: AppClient;
  /** Unpair on purpose, from the settings. */
  unpair(): Promise<void>;
  /** Which error it was, for `strings.errors`. If the core removed this phone, the app returns to pairing. */
  handle(error: unknown): ErrorCode;
}

export const SessionContext = createContext<Session | undefined>(undefined);

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error('useSession needs a paired phone.');
  return session;
}
