import { useCallback, useEffect, useMemo, useState } from 'react';
import { ActivityIndicator, Alert, Linking, View } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';
import { StatusBar } from 'expo-status-bar';
import { isPublicPairingLink, parsePairingLink, type PairingTarget } from '@pebbo/contracts';
import { announce } from './accessibility';
import { createClient, type Fetch } from './api/client';
import { ApprovalsProvider } from './approvals';
import { DemoMode } from './demo/DemoMode';
import { errorCode } from './errors';
import { LanguageProvider, useLatestStrings, useStrings } from './i18n';
import { Navigation } from './navigation';
import { NotificationsProvider } from './notifications';
import { forgetCredentials, loadCredentials, unpairPhone, type Credentials } from './pairing';
import { PairingScreen, type NoticeReason, type PairingNotice } from './screens/PairingScreen';
import { SessionContext, type Session } from './session';
import { languageStore, secureCredentials, type ValueStore } from './storage';
import { useTheme } from './theme';

/** Everything the app needs from outside. Tests pass their own, and the demo mode gets none of it. */
export interface Services {
  fetch: Fetch;
  credentials: ValueStore;
  language: ValueStore;
}

const PHONE: Services = {
  fetch: (input, init) => fetch(input, init),
  credentials: secureCredentials,
  language: languageStore,
};

// Also matches pairing links the app cannot use, to say so instead of doing nothing.
const PAIRING_LINK = /^\s*pebbo:(\/\/)?pair\b/i;

type Scan = { target: PairingTarget } | { problem: NoticeReason };

function readScan(url: string | null | undefined): Scan | undefined {
  if (!url || !PAIRING_LINK.test(url)) return undefined;
  const target = parsePairingLink(url);
  if (target) return { target };
  return { problem: isPublicPairingLink(url) ? 'linkPublic' : 'link' };
}

export function App({ services = PHONE }: { services?: Services }) {
  const theme = useTheme();
  return (
    <SafeAreaProvider>
      <StatusBar style={theme.dark ? 'light' : 'dark'} />
      <LanguageProvider store={services.language}>
        <Main services={services} />
      </LanguageProvider>
    </SafeAreaProvider>
  );
}

function Main({ services }: { services: Services }) {
  const theme = useTheme();
  const strings = useStrings();
  const latest = useLatestStrings();
  // undefined while loading, null when this phone is not paired.
  const [credentials, setCredentials] = useState<Credentials | null>();
  const [scan, setScan] = useState<Scan>();
  const [target, setTarget] = useState<PairingTarget>();
  const [notice, setNotice] = useState<PairingNotice>();
  // Kept nowhere, so the app always starts with the phone's own pairing.
  const [demo, setDemo] = useState(false);

  useEffect(() => {
    loadCredentials(services.credentials).then(
      (stored) => setCredentials(stored ?? null),
      () => {
        setNotice({ reason: 'storage' });
        setCredentials(null);
      },
    );
  }, [services]);

  // The QR code in the control centre is a pebbo://pair link that the camera opens here.
  useEffect(() => {
    const open = (url: string | null | undefined) => {
      const read = readScan(url);
      if (read) setScan(read);
    };
    void Linking.getInitialURL().then(open);
    const subscription = Linking.addEventListener('url', ({ url }) => open(url));
    return () => subscription.remove();
  }, []);

  useEffect(() => {
    // A link can arrive before the app knows whether this phone is paired.
    if (!scan || credentials === undefined) return;
    setScan(undefined);
    if (credentials) {
      Alert.alert(strings.pairing.alreadyTitle, strings.pairing.alreadyText, [{ text: strings.common.ok }]);
      return;
    }
    // Whoever scans a code wants to pair, so it ends the demo.
    setDemo(false);
    if ('target' in scan) {
      setTarget(scan.target);
      setNotice(undefined);
    } else {
      setNotice({ reason: scan.problem });
    }
  }, [scan, credentials, strings]);

  const leave = useCallback((reason?: NoticeReason) => {
    setNotice(reason && { reason });
    setCredentials(null);
  }, []);

  const startDemo = useCallback(() => {
    // It is still true afterwards, but has been said by now.
    setNotice((current) => current && { ...current, said: true });
    setDemo(true);
  }, []);

  const leaveDemo = useCallback(() => {
    setDemo(false);
    announce(latest.current.demo.left);
  }, [latest]);

  if (credentials === undefined) {
    return (
      <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center', backgroundColor: theme.background }}>
        <ActivityIndicator accessibilityLabel={strings.common.loading} color={theme.accent} />
      </View>
    );
  }
  if (credentials === null && demo) return <DemoMode leave={leaveDemo} />;
  if (credentials === null) {
    return (
      <PairingScreen
        target={target}
        notice={notice}
        fetch={services.fetch}
        store={services.credentials}
        onDemo={startDemo}
        onPaired={(paired) => {
          setTarget(undefined);
          setNotice(undefined);
          // Someone can tap both in the same moment. The pairing counts.
          setDemo(false);
          setCredentials(paired);
        }}
      />
    );
  }
  return <Paired credentials={credentials} services={services} leave={leave} />;
}

function Paired({
  credentials,
  services,
  leave,
}: {
  credentials: Credentials;
  services: Services;
  leave(reason?: NoticeReason): void;
}) {
  const session = useMemo<Session>(() => {
    const { address, token } = credentials;
    const client = createClient({ address, token, fetch: services.fetch });
    // Requests can outlive the session: an answer in the chat takes up to 90 seconds. By then the
    // phone may be paired again, so a late answer must not touch the new pairing.
    let ended = false;
    return {
      person: credentials.person,
      client,
      active: () => !ended,
      announce: (text) => {
        if (!ended) announce(text);
      },
      handle: (error) => {
        const code = errorCode(error);
        if (code === 'unpaired' && !ended) {
          ended = true;
          // The token is worthless now. If it cannot be deleted, the next start ends up here again.
          forgetCredentials(services.credentials, token).catch(() => undefined);
          leave('removed');
        }
        return code;
      },
      pairing: {
        address,
        role: credentials.person.role,
        phoneName: credentials.phoneName,
        version: async () => (await client.me()).version,
        unpair: async () => {
          // The question about it can still be open when the session ends another way.
          if (ended) return false;
          ended = true;
          try {
            const told = await unpairPhone(client.unpair, services.credentials, token);
            leave(told ? undefined : 'unpairedHereOnly');
            return told;
          } catch (error) {
            ended = false;
            throw error;
          }
        },
      },
    };
  }, [credentials, services, leave]);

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
