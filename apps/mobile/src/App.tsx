import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ActivityIndicator, Alert, AppState, Linking, View } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';
import { StatusBar } from 'expo-status-bar';
import { isPublicPairingLink, parsePairingLink, type PairingTarget } from '@pebbo/contracts';
import { announce } from './accessibility';
import { createClient } from './api/client';
import { ApprovalsProvider } from './approvals';
import { DemoMode } from './demo/DemoMode';
import { errorCode } from './errors';
import { LanguageProvider, useLatestStrings, useStrings } from './i18n';
import { Navigation } from './navigation';
import { NotificationsProvider } from './notifications';
import { forgetCredentials, rememberChange, rememberName, unpairPhone, type Credentials } from './pairing';
import { freePlace, indexAt, loadPebbos, namesOf, PebbosContext, type PairedPebbo, type Pebbos } from './pebbos';
import { Away } from './relay/away';
import type { RelaySocket } from './relay/line';
import { phoneRandom } from './relay/random';
import { Way, type WayParts } from './relay/way';
import { PairingScreen, type NoticeReason, type PairingNotice } from './screens/PairingScreen';
import { RefusedScreen } from './screens/RefusedScreen';
import { SessionContext, type Session } from './session';
import { languageStore, securePairings, selectionStore, type ValueStore } from './storage';
import { useTheme } from './theme';

/** Everything the app needs from outside. Tests pass their own, and the demo mode gets none of it. */
export interface Services extends WayParts {
  /** One place for the access to each Pebbo. */
  pairings: ValueStore[];
  selection: ValueStore;
  language: ValueStore;
}

const PHONE: Services = {
  fetch: (input, init) => fetch(input, init),
  relay: {
    open: (url) => new WebSocket(url) as unknown as RelaySocket,
    random: phoneRandom,
    now: () => performance.now(),
  },
  pairings: securePairings,
  selection: selectionStore,
  language: languageStore,
};

// Also matches pairing links the app cannot use, to say so instead of doing nothing.
const PAIRING_LINK = /^\s*pebbo:(\/\/)?pair\b/i;

type Scan = { target: PairingTarget } | { problem: NoticeReason };

/**
 * How a pairing ended: by the person, where `unpairedHereOnly` means that the core did not confirm it,
 * or `ended` by the core itself, which only the relay's session can prove.
 */
type End = 'unpaired' | 'unpairedHereOnly' | 'ended';

function readScan(url: string | null | undefined): Scan | undefined {
  if (!url || !PAIRING_LINK.test(url)) return undefined;
  const target = parsePairingLink(url);
  if (target) return { target };
  return { problem: isPublicPairingLink(url) ? 'linkPublic' : 'link' };
}

const sameToken = (one: Credentials, other: Credentials) => one.token === other.token;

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
  // undefined while loading, empty when this phone is not paired.
  const [pebbos, setPebbos] = useState<PairedPebbo[]>();
  const [selected, setSelected] = useState<number>();
  const [unreadable, setUnreadable] = useState<number[]>([]);
  // The tokens a Pebbo refused. It is not asked again until the person says so, or the app starts anew.
  const [refused, setRefused] = useState<string[]>([]);
  // The pairing screen, although there is a Pebbo already.
  const [adding, setAdding] = useState(false);
  const [scan, setScan] = useState<Scan>();
  const [target, setTarget] = useState<PairingTarget>();
  const [notice, setNotice] = useState<PairingNotice>();
  // Kept nowhere, so the app always starts with the phone's own pairing.
  const [demo, setDemo] = useState(false);
  /** The same as the state, for answers that arrive later. */
  const now = useRef<{ pebbos: PairedPebbo[]; selected: number | undefined }>({ pebbos: [], selected: undefined });

  const keep = useCallback((next: PairedPebbo[], shown: number | undefined) => {
    now.current = { pebbos: next, selected: shown };
    setPebbos(next);
    setSelected(shown);
  }, []);

  const show = useCallback(
    (next: PairedPebbo[], slot: number) => {
      keep(next, slot);
      // If it cannot be stored, the app opens with another one next time.
      services.selection.save(String(slot)).catch(() => undefined);
    },
    [keep, services],
  );

  useEffect(() => {
    void loadPebbos(services.pairings, services.selection).then((stored) => {
      if (stored.pebbos.length === 0 && stored.unreadable.length > 0) setNotice({ reason: 'storage' });
      setUnreadable(stored.unreadable);
      const found = stored.pebbos.find(({ slot }) => slot === stored.selected) ?? stored.pebbos[0];
      keep(stored.pebbos, found?.slot);
    });
  }, [services, keep]);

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

  const place = freePlace(services.pairings, pebbos ?? [], unreadable);
  const full = place === undefined;

  useEffect(() => {
    // A link can arrive before the app knows whether this phone is paired.
    if (!scan || pebbos === undefined) return;
    setScan(undefined);
    if (pebbos.length > 0 && !adding) {
      const { pebbos: texts, notices, common } = latest.current;
      if ('problem' in scan || full) {
        Alert.alert(texts.add, 'problem' in scan ? notices[scan.problem] : texts.full, [{ text: common.ok }]);
        return;
      }
      // Any app can open such a link, so it does not take the person away from what they are doing.
      Alert.alert(texts.add, texts.scanned, [
        { text: common.cancel, style: 'cancel' },
        {
          text: texts.next,
          onPress: () => {
            setNotice(undefined);
            setTarget(scan.target);
            setAdding(true);
          },
        },
      ]);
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
  }, [scan, pebbos, adding, full, latest]);

  /** One pairing is over. The others stay as they are. */
  const leave = useCallback(
    (gone: Credentials, end: End) => {
      const { pebbos: before, selected: shown } = now.current;
      const index = before.findIndex(({ credentials }) => sameToken(credentials, gone));
      const ended = before[index];
      if (!ended) return;
      const rest = before.filter((pebbo) => pebbo !== ended);
      const next = rest.find(({ slot }) => slot === shown) ?? rest[0];
      const texts = latest.current;
      if (!next) {
        keep(rest, undefined);
        setNotice(end === 'unpaired' ? undefined : { reason: end });
        if (end === 'unpaired') announce(texts.settings.unpaired);
        return;
      }
      const name = namesOf(before)[index] ?? '';
      const lines = [texts.pebbos.ended[end](name)];
      if (next.slot === shown) {
        keep(rest, shown);
      } else {
        show(rest, next.slot);
        lines.push(texts.pebbos.now(namesOf(rest)[rest.indexOf(next)] ?? ''));
      }
      Alert.alert(name, lines.join(' '), [{ text: texts.common.ok }]);
    },
    [keep, show, latest],
  );

  const rename = useCallback((renamed: Credentials) => {
    const { pebbos: before, selected: shown } = now.current;
    keep(
      before.map((pebbo) => (sameToken(pebbo.credentials, renamed) ? { ...pebbo, credentials: renamed } : pebbo)),
      shown,
    );
  }, [keep]);

  const refuse = useCallback(({ token }: Credentials) => setRefused((tokens) => [...tokens, token]), []);
  const forgive = ({ token }: Credentials) => setRefused((tokens) => tokens.filter((other) => other !== token));

  const startDemo = useCallback(() => {
    // It is still true afterwards, but has been said by now.
    setNotice((current) => current && { ...current, said: true });
    setDemo(true);
  }, []);

  const leaveDemo = useCallback(() => {
    setDemo(false);
    announce(latest.current.demo.left);
  }, [latest]);

  const current = pebbos?.find(({ slot }) => slot === selected);
  const choice = useMemo<Pebbos>(() => {
    const list = pebbos ?? [];
    const names = namesOf(list);
    return {
      names,
      shown: list.findIndex(({ slot }) => slot === selected),
      select: (index) => {
        const chosen = list[index];
        if (!chosen || chosen.slot === selected) return;
        show(now.current.pebbos, chosen.slot);
        announce(latest.current.pebbos.now(names[index] ?? ''));
      },
      add: full
        ? undefined
        : () => {
            setNotice(undefined);
            setTarget(undefined);
            setAdding(true);
          },
      several: list.length + unreadable.length > 1,
      unreadable: unreadable.length > 0,
    };
  }, [pebbos, selected, full, unreadable, show, latest]);

  if (pebbos === undefined) {
    return (
      <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center', backgroundColor: theme.background }}>
        <ActivityIndicator accessibilityLabel={strings.common.loading} color={theme.accent} />
      </View>
    );
  }
  if (!current && demo) return <DemoMode leave={leaveDemo} />;
  if (place && (!current || adding)) {
    return (
      <PairingScreen
        target={target}
        notice={notice}
        fetch={services.fetch}
        place={place}
        nameAt={(address) => choice.names[indexAt(pebbos, address)]}
        onDemo={startDemo}
        back={
          current && {
            name: choice.names[choice.shown] ?? '',
            // The access of a pairing that is not confirmed yet is stored. It is looked at when it is opened.
            leave: (unconfirmed) => {
              if (unconfirmed) keep(inOrder([...now.current.pebbos, unconfirmed]), now.current.selected);
              setTarget(undefined);
              setAdding(false);
            },
          }
        }
        onPaired={(added) => {
          setTarget(undefined);
          setNotice(undefined);
          setAdding(false);
          // Someone can tap both in the same moment. The pairing counts.
          setDemo(false);
          setUnreadable((slots) => slots.filter((other) => other !== added.slot));
          show(inOrder([...now.current.pebbos, added]), added.slot);
        }}
      />
    );
  }
  if (!current) return null; // Without a Pebbo there is a free place.
  return (
    <PebbosContext.Provider value={choice}>
      {/* Another Pebbo gets screens of its own, so nothing of the one before is left on them. */}
      {refused.includes(current.credentials.token) ? (
        <RefusedScreen
          key={current.credentials.token}
          pebbo={current}
          services={services}
          onAccepted={() => forgive(current.credentials)}
          onRemoved={(told) => {
            forgive(current.credentials);
            leave(current.credentials, told ? 'unpaired' : 'unpairedHereOnly');
          }}
          onEnded={() => {
            forgive(current.credentials);
            leave(current.credentials, 'ended');
          }}
        />
      ) : (
        <Paired
          key={current.credentials.token}
          initial={current}
          services={services}
          refuse={refuse}
          rename={rename}
          leave={leave}
        />
      )}
    </PebbosContext.Provider>
  );
}

const inOrder = (pebbos: PairedPebbo[]) => pebbos.sort((one, other) => one.slot - other.slot);

function Paired({
  initial,
  services,
  refuse,
  rename,
  leave,
}: {
  initial: PairedPebbo;
  services: Services;
  refuse(credentials: Credentials): void;
  rename(credentials: Credentials): void;
  leave(credentials: Credentials, end: End): void;
}) {
  // A new name for the same pairing must not begin another session.
  const [{ store, credentials }] = useState(initial);
  const { session, way, close } = useMemo(() => {
    const { address, token } = credentials;
    const way = new Way(credentials, credentials.relay, services);
    const client = createClient({ address, token, fetch: way.fetch });
    // Requests can outlive the session: an answer in the chat takes up to 90 seconds. By then the
    // phone may show another Pebbo or be paired again, so a late answer must not touch that.
    let ended = false;
    let closed = false;
    const active = () => !ended && !closed;
    let known = credentials;
    /** What changes is written one after the other, and before the access is deleted or not at all. */
    let writing = Promise.resolve();
    const write = (change: () => Promise<Credentials>): Promise<void> => {
      const written = writing.then(async () => {
        const next = active() ? await change() : known;
        if (next === known) return;
        known = next;
        rename(next);
      });
      writing = written.catch(() => undefined);
      return written;
    };
    const away = new Away(credentials, {
      way,
      ask: client.relay,
      keep: (relay) => write(() => rememberChange(store, known, { ...known, relay })),
    });

    const opened: Session = {
      person: credentials.person,
      client,
      active,
      announce: (text) => {
        if (active()) announce(text);
      },
      handle: (error) => {
        const code = errorCode(error);
        if (code === 'unpaired' && active()) {
          // The access stays: another Pebbo with the same address may have answered.
          ended = true;
          refuse(credentials);
        }
        if (code === 'ended' && active()) {
          ended = true;
          // If it cannot be deleted, the core refuses it all the same.
          void writing
            .then(() => forgetCredentials(store, token))
            .catch(() => undefined)
            .then(() => leave(credentials, 'ended'));
        }
        return code;
      },
      pairing: {
        address,
        role: credentials.person.role,
        phoneName: credentials.phoneName,
        away,
        version: async () => {
          const { version, instance } = await client.me();
          // Without its name the pairing is just as good.
          write(() => rememberName(store, known, instance)).catch(() => undefined);
          return version;
        },
        unpair: async () => {
          // The question about it can still be open when the session ends another way.
          if (!active()) return;
          ended = true;
          try {
            await writing;
            const told = await unpairPhone(client.unpair, store, token);
            leave(credentials, told ? 'unpaired' : 'unpairedHereOnly');
          } catch (error) {
            ended = false;
            throw error;
          }
        },
      },
    };
    return {
      session: opened,
      way,
      close: () => {
        closed = true;
        way.close();
      },
    };
  }, [credentials, store, services, refuse, rename, leave]);

  useEffect(() => close, [close]);
  // Whoever leaves the app may come back to it somewhere else. In a layout effect, so that this hears
  // of it before the screens, which ask at once.
  useLayoutEffect(() => {
    const subscription = AppState.addEventListener('change', () => way.unsure());
    return () => subscription.remove();
  }, [way]);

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
