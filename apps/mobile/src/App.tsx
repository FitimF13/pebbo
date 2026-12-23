import { useCallback, useEffect, useMemo, useState } from 'react';
import { ActivityIndicator, Alert, Linking, View } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';
import { StatusBar } from 'expo-status-bar';
import { parsePairingLink, type PairingTarget } from '@pebbo/contracts';
import { createClient, type Fetch } from './api/client';
import { errorCode } from './errors';
import { LanguageProvider, useStrings } from './i18n';
import { Navigation } from './navigation';
import { NotificationsProvider } from './notifications';
import { loadCredentials, unpairPhone, type Credentials } from './pairing';
import { PairingScreen, type PairingNotice } from './screens/PairingScreen';
import { SessionContext, type Session } from './session';
import { languageStore, secureCredentials, type ValueStore } from './storage';
import { useTheme } from './theme';

/** Everything the app needs from outside. Tests, and later the demo mode, pass their own. */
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
const PAIRING_LINK = /^pebbo:(\/\/)?pair\b/i;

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
  // undefined while loading, null when this phone is not paired.
  const [credentials, setCredentials] = useState<Credentials | null>();
  const [target, setTarget] = useState<PairingTarget>();
  const [notice, setNotice] = useState<PairingNotice>();

  useEffect(() => {
    loadCredentials(services.credentials).then(
      (stored) => setCredentials(stored ?? null),
      () => {
        setNotice('storage');
        setCredentials(null);
      },
    );
  }, [services]);

  // The QR code in the control centre is a pebbo://pair link that the camera opens here.
  useEffect(() => {
    const open = (url: string | null | undefined) => {
      const link = url ? parsePairingLink(url) : undefined;
      if (link) {
        setTarget(link);
        setNotice(undefined);
      } else if (url && PAIRING_LINK.test(url)) {
        setNotice('link');
      }
    };
    void Linking.getInitialURL().then(open);
    const subscription = Linking.addEventListener('url', ({ url }) => open(url));
    return () => subscription.remove();
  }, []);

  useEffect(() => {
    if (credentials && target) {
      Alert.alert(strings.pairing.alreadyTitle, strings.pairing.alreadyText, [{ text: strings.common.ok }]);
      setTarget(undefined);
    }
  }, [credentials, target, strings]);

  const leave = useCallback((reason?: PairingNotice) => {
    setNotice(reason);
    setCredentials(null);
  }, []);

  if (credentials === undefined) {
    return (
      <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center', backgroundColor: theme.background }}>
        <ActivityIndicator accessibilityLabel={strings.common.loading} color={theme.accent} />
      </View>
    );
  }
  if (credentials === null) {
    return (
      <PairingScreen
        target={target}
        notice={notice}
        fetch={services.fetch}
        store={services.credentials}
        onPaired={(paired) => {
          setTarget(undefined);
          setNotice(undefined);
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
  leave(reason?: PairingNotice): void;
}) {
  const session = useMemo<Session>(() => {
    const client = createClient({ address: credentials.address, token: credentials.token, fetch: services.fetch });
    return {
      credentials,
      client,
      handle: (error) => {
        const code = errorCode(error);
        if (code === 'unpaired') {
          // The token is worthless now. If it cannot be deleted, the next start ends up here again.
          services.credentials.clear().catch(() => undefined);
          leave('removed');
        }
        return code;
      },
      unpair: async () => {
        const told = await unpairPhone(client.unpair, services.credentials);
        leave(told ? undefined : 'unpairedHereOnly');
      },
    };
  }, [credentials, services, leave]);

  return (
    <SessionContext.Provider value={session}>
      <NotificationsProvider>
        <Navigation />
      </NotificationsProvider>
    </SessionContext.Provider>
  );
}
