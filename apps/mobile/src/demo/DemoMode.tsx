/**
 * The demo mode: the whole app with a made-up Pebbo, for people without one and for store reviews
 * (decision 162). It gets nothing of `Services`, so nothing in it can reach the network, the stored
 * pairing or the stored language. Everything is gone when it is left or the app closes.
 */
import { useEffect, useMemo, useState } from 'react';
import { announce } from '../accessibility';
import { ApprovalsProvider } from '../approvals';
import { errorCode } from '../errors';
import { LanguageProvider, useLatestStrings, useLocalisation, useStrings } from '../i18n';
import { Navigation } from '../navigation';
import { NotificationsProvider } from '../notifications';
import { SessionContext, type Session } from '../session';
import type { ValueStore } from '../storage';
import { createDemoClient, PERSON_ID } from './client';

/** A value that is kept only as long as the demo runs. */
function inMemory(value: string | null): ValueStore {
  return {
    load: async () => value,
    save: async (next) => void (value = next),
    clear: async () => void (value = null),
  };
}

export function DemoMode({ leave }: { leave(): void }) {
  // The demo starts in the app's language. A choice made in it does not change the app's own.
  const { preference } = useLocalisation();
  const [language] = useState(() => inMemory(preference));
  return (
    <LanguageProvider store={language}>
      <DemoSession leave={leave} />
    </LanguageProvider>
  );
}

function DemoSession({ leave }: { leave(): void }) {
  const { demo } = useStrings();
  const latest = useLatestStrings();
  const [running] = useState(() => {
    let ended = false;
    const end = () => {
      ended = true;
    };
    return {
      end,
      client: createDemoClient(() => latest.current),
      active: () => !ended,
      announce: (text: string) => {
        if (!ended) announce(text);
      },
      handle: errorCode,
    };
  });
  const { end, client, active, announce: say, handle } = running;

  // A QR code that is scanned ends the demo as well.
  useEffect(() => end, [end]);

  useEffect(() => say(latest.current.demo.started), [say, latest]);

  const session = useMemo<Session>(
    () => ({
      person: { id: PERSON_ID, name: demo.person },
      client,
      active,
      announce: say,
      handle,
      demo: {
        leave: () => {
          end();
          leave();
        },
      },
    }),
    [demo, client, active, say, handle, end, leave],
  );

  return (
    <SessionContext.Provider value={session}>
      <NotificationsProvider>
        <ApprovalsProvider>
          <Navigation />
        </ApprovalsProvider>
      </NotificationsProvider>
    </SessionContext.Provider>
  );
}
