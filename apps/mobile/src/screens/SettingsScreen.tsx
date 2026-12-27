import { useCallback, useState } from 'react';
import { Alert, ScrollView, StyleSheet, View } from 'react-native';
import { useFocusEffect } from '@react-navigation/native';
import { Choice } from '../components/Choice';
import { NativeButton } from '../components/NativeButton';
import { Screen } from '../components/Screen';
import { Card, Muted, Notice, Row, SectionTitle } from '../components/ui';
import type { ErrorCode } from '../errors';
import { useLatestStrings, useLocalisation, useStrings } from '../i18n';
import { LANGUAGE_PREFERENCES } from '../i18n/language';
import { usePebbos } from '../pebbos';
import { useReport, useSession, type Pairing } from '../session';
import { useSingleRun } from '../singleRun';
import { column, useTheme } from '../theme';
import { AwaySection } from './AwaySection';
import { DeliverySection } from './DeliverySection';
import { VoiceSection } from './VoiceSection';

type Connection = { state: 'connecting' } | { state: 'connected'; version: string } | { state: 'failed'; error: ErrorCode };

export function SettingsScreen() {
  const theme = useTheme();
  const { pairing, demo } = useSession();
  return (
    <Screen>
      <ScrollView
        contentInsetAdjustmentBehavior="automatic"
        automaticallyAdjustKeyboardInsets
        keyboardShouldPersistTaps="handled"
        style={{ backgroundColor: theme.background }}
        contentContainerStyle={styles.content}
      >
        {demo ? <AboutDemo leave={demo.leave} /> : <PhoneAndConnection pairing={pairing} />}
        {pairing && <AwaySection away={pairing.away} />}
        <DeliverySection />
        <VoiceSection />
        <LanguageChoice />
        {pairing && <OtherPebbos />}
        {pairing && <Unpair pairing={pairing} />}
      </ScrollView>
    </Screen>
  );
}

/** Takes the place of the pairing, because the demo has none. */
function AboutDemo({ leave }: { leave(): void }) {
  const { demo } = useStrings();
  return (
    <>
      <SectionTitle>{demo.about}</SectionTitle>
      <Card>
        <Muted>{demo.aboutData}</Muted>
        <Muted>{demo.aboutPebbo}</Muted>
        <NativeButton wide label={demo.leave} onPress={leave} />
      </Card>
    </>
  );
}

function PhoneAndConnection({ pairing }: { pairing: Pairing }) {
  const theme = useTheme();
  const strings = useStrings();
  const { person, announce: announceInSession } = useSession();
  const latest = useLatestStrings();
  const report = useReport();
  const [connection, setConnection] = useState<Connection>({ state: 'connecting' });
  const texts = strings.settings;
  const pebbos = usePebbos();

  const ask = useCallback(async (): Promise<boolean> => {
    try {
      setConnection({ state: 'connected', version: await pairing.version() });
      return true;
    } catch (cause) {
      setConnection({ state: 'failed', error: report(cause) });
      return false;
    }
  }, [pairing, report]);
  const { run: connect, running: connecting } = useSingleRun(ask);

  useFocusEffect(
    useCallback(() => {
      void connect();
    }, [connect]),
  );

  async function check() {
    setConnection({ state: 'connecting' });
    // By now the language may have changed or the phone may be unpaired.
    if (await connect()) announceInSession(latest.current.settings.connected);
  }

  const status = { connecting: texts.connecting, connected: texts.connected, failed: texts.disconnected }[connection.state];

  return (
    <>
      <SectionTitle>{texts.phone}</SectionTitle>
      <Card>
        <Row label={texts.person} value={`${person.name} (${strings.roles[pairing.role]})`} />
        <Row label={texts.name} value={pairing.phoneName} />
      </Card>

      <SectionTitle>{texts.connection}</SectionTitle>
      <Card>
        <Row label="Pebbo" value={pebbos?.names[pebbos.shown] ?? ''} />
        <Row label={texts.status} value={status} dot={connection.state === 'connected' ? theme.success : theme.muted} />
        <Row label={texts.address} value={pairing.address} />
        {connection.state === 'connected' && <Row label={texts.version} value={connection.version} />}
        {connection.state === 'failed' && <Notice>{strings.errors[connection.error]}</Notice>}
        <NativeButton kind="quiet" wide label={texts.check} disabled={connecting} onPress={() => void check()} />
      </Card>
    </>
  );
}

function LanguageChoice() {
  const { strings, preference, setPreference } = useLocalisation();
  const { demo } = useSession();
  const texts = strings.settings;
  const languages = { system: texts.languageAuto, de: 'Deutsch', en: 'English' };
  return (
    <>
      <SectionTitle>{texts.language}</SectionTitle>
      <Card>
        <Choice
          label={texts.language}
          values={LANGUAGE_PREFERENCES.map((choice) => languages[choice])}
          selected={LANGUAGE_PREFERENCES.indexOf(preference)}
          onChange={(index) => {
            const choice = LANGUAGE_PREFERENCES[index];
            if (choice) setPreference(choice);
          }}
        />
        <Muted>{demo ? strings.demo.languageHint : texts.languageHint}</Muted>
      </Card>
    </>
  );
}

/** Pair this phone with one more Pebbo. The bar at the bottom changes between them. */
function OtherPebbos() {
  const { pebbos: texts } = useStrings();
  const pebbos = usePebbos();
  if (!pebbos) return null;
  return (
    <>
      <SectionTitle>{texts.title}</SectionTitle>
      <Card>
        <Muted>{pebbos.add ? texts.hint : texts.full}</Muted>
        {pebbos.unreadable && <Notice>{texts.unreadable}</Notice>}
        {pebbos.add && <NativeButton kind="quiet" wide label={texts.add} onPress={pebbos.add} />}
      </Card>
    </>
  );
}

function Unpair({ pairing }: { pairing: Pairing }) {
  const strings = useStrings();
  const report = useReport();
  const pebbos = usePebbos();
  const [unpairing, setUnpairing] = useState(false);
  const [error, setError] = useState<ErrorCode>();
  const texts = strings.settings;

  async function unpairNow() {
    setUnpairing(true);
    setError(undefined);
    try {
      await pairing.unpair();
    } catch (cause) {
      setError(report(cause));
      setUnpairing(false);
    }
  }

  function confirmUnpair() {
    const several = pebbos?.several ? pebbos.names[pebbos.shown] : undefined;
    const title = several ? strings.pebbos.unpairTitle(several) : texts.unpairTitle;
    Alert.alert(title, several ? strings.pebbos.unpairText : texts.unpairText, [
      { text: strings.common.cancel, style: 'cancel' },
      { text: texts.unpair, style: 'destructive', onPress: () => void unpairNow() },
    ]);
  }

  return (
    <>
      <View style={styles.more}>
        <Muted>{texts.more}</Muted>
      </View>
      {error && <Notice>{strings.errors[error]}</Notice>}
      <NativeButton
        kind="danger"
        wide
        label={unpairing ? texts.unpairing : texts.unpair}
        disabled={unpairing}
        onPress={confirmUnpair}
      />
    </>
  );
}

const styles = StyleSheet.create({
  content: { ...column, padding: 16, gap: 10 },
  more: { marginHorizontal: 16, marginVertical: 12 },
});
