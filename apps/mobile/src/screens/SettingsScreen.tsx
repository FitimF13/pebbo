import { useCallback, useState } from 'react';
import { Alert, ScrollView, StyleSheet, View } from 'react-native';
import { SegmentedControl } from '@expo/ui/community/segmented-control';
import { useFocusEffect } from '@react-navigation/native';
import { announce } from '../accessibility';
import { NativeButton } from '../components/NativeButton';
import { Screen } from '../components/Screen';
import { Card, Muted, Notice, Row, SectionTitle } from '../components/ui';
import type { ErrorCode } from '../errors';
import { useLatestStrings, useLocalisation, useStrings } from '../i18n';
import { LANGUAGE_PREFERENCES } from '../i18n/language';
import { useReport, useSession, type Pairing } from '../session';
import { useSingleRun } from '../singleRun';
import { column, useTheme } from '../theme';
import { DeliverySection } from './DeliverySection';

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
        <DeliverySection />
        <LanguageChoice />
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
  const theme = useTheme();
  const { strings, preference, setPreference } = useLocalisation();
  const { demo } = useSession();
  const texts = strings.settings;
  const languages = { system: texts.languageAuto, de: 'Deutsch', en: 'English' };
  return (
    <>
      <SectionTitle>{texts.language}</SectionTitle>
      <Card>
        <SegmentedControl
          accessibilityLabel={texts.language}
          appearance={theme.dark ? 'dark' : 'light'}
          values={LANGUAGE_PREFERENCES.map((choice) => languages[choice])}
          selectedIndex={LANGUAGE_PREFERENCES.indexOf(preference)}
          onChange={({ nativeEvent }) => {
            const choice = LANGUAGE_PREFERENCES[nativeEvent.selectedSegmentIndex];
            if (choice) setPreference(choice);
          }}
        />
        <Muted>{demo ? strings.demo.languageHint : texts.languageHint}</Muted>
      </Card>
    </>
  );
}

function Unpair({ pairing }: { pairing: Pairing }) {
  const strings = useStrings();
  const latest = useLatestStrings();
  const report = useReport();
  const [unpairing, setUnpairing] = useState(false);
  const [error, setError] = useState<ErrorCode>();
  const texts = strings.settings;

  async function unpairNow() {
    setUnpairing(true);
    setError(undefined);
    try {
      // If the core does not know, the pairing screen says what is left to do.
      if (await pairing.unpair()) announce(latest.current.settings.unpaired);
    } catch (cause) {
      setError(report(cause));
      setUnpairing(false);
    }
  }

  function confirmUnpair() {
    Alert.alert(texts.unpairTitle, texts.unpairText, [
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
