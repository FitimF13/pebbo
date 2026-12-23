import { useCallback, useState } from 'react';
import { Alert, Platform, ScrollView, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-screens/experimental';
import { SegmentedControl } from '@expo/ui/community/segmented-control';
import { useFocusEffect } from '@react-navigation/native';
import { announce, useLargeText } from '../accessibility';
import { NativeButton } from '../components/NativeButton';
import { AppText, Card, Muted, Notice, SectionTitle } from '../components/ui';
import type { ErrorCode } from '../errors';
import { useLocalisation } from '../i18n';
import { LANGUAGE_PREFERENCES } from '../i18n/language';
import { useSession } from '../session';
import { column, useTheme } from '../theme';

type Connection = { state: 'connecting' } | { state: 'connected'; version: string } | { state: 'failed'; error: ErrorCode };

export function SettingsScreen() {
  const theme = useTheme();
  const { strings, preference, setPreference } = useLocalisation();
  const { client, credentials, unpair, handle } = useSession();
  const [connection, setConnection] = useState<Connection>({ state: 'connecting' });
  const [unpairing, setUnpairing] = useState(false);
  const [error, setError] = useState<ErrorCode>();
  const texts = strings.settings;

  const connect = useCallback(async (): Promise<Connection> => {
    let result: Connection;
    try {
      result = { state: 'connected', version: (await client.me()).version };
    } catch (cause) {
      result = { state: 'failed', error: handle(cause) };
    }
    setConnection(result);
    return result;
  }, [client, handle]);

  useFocusEffect(
    useCallback(() => {
      void connect();
    }, [connect]),
  );

  async function check() {
    setConnection({ state: 'connecting' });
    const result = await connect();
    announce(result.state === 'failed' ? strings.errors[result.error] : texts.connected);
  }

  async function unpairNow() {
    setUnpairing(true);
    try {
      await unpair();
    } catch (cause) {
      setError(handle(cause));
      setUnpairing(false);
    }
  }

  function confirmUnpair() {
    Alert.alert(texts.unpairTitle, texts.unpairText, [
      { text: strings.common.cancel, style: 'cancel' },
      { text: texts.unpair, style: 'destructive', onPress: () => void unpairNow() },
    ]);
  }

  const status = { connecting: texts.connecting, connected: texts.connected, failed: texts.disconnected }[connection.state];
  const languages = { system: texts.languageAuto, de: 'Deutsch', en: 'English' };

  return (
    <SafeAreaView edges={{ bottom: Platform.OS === 'android' }}>
      <ScrollView
        contentInsetAdjustmentBehavior="automatic"
        style={{ backgroundColor: theme.background }}
        contentContainerStyle={styles.content}
      >
        <SectionTitle>{texts.phone}</SectionTitle>
        <Card>
          <Row label={texts.person} value={`${credentials.person.name} (${strings.roles[credentials.person.role]})`} />
          <Row label={texts.name} value={credentials.phoneName} />
        </Card>

        <SectionTitle>{texts.connection}</SectionTitle>
        <Card>
          <Row label={texts.status} value={status} dot={connection.state === 'connected' ? theme.success : theme.muted} />
          <Row label={texts.address} value={credentials.address} />
          {connection.state === 'connected' && <Row label={texts.version} value={connection.version} />}
          {connection.state === 'failed' && <Notice>{strings.errors[connection.error]}</Notice>}
          <NativeButton
            kind="quiet"
            wide
            label={texts.check}
            disabled={connection.state === 'connecting'}
            onPress={() => void check()}
          />
        </Card>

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
          <Muted>{texts.languageHint}</Muted>
        </Card>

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
      </ScrollView>
    </SafeAreaView>
  );
}

/** A label and its value, read as one. With large text the value gets its own line. */
function Row({ label, value, dot }: { label: string; value: string; dot?: string }) {
  const theme = useTheme();
  const large = useLargeText();
  return (
    <View accessible accessibilityLabel={`${label}: ${value}`} style={[styles.row, large && styles.rowLarge]}>
      <AppText style={[styles.label, { color: theme.muted }]}>{label}</AppText>
      <View style={styles.value}>
        {dot && <View style={[styles.dot, { backgroundColor: dot }]} />}
        <Text selectable style={[styles.valueText, { color: theme.text, textAlign: large ? 'left' : 'right' }]}>
          {value}
        </Text>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  content: { ...column, padding: 16, gap: 10 },
  more: { marginHorizontal: 16, marginVertical: 12 },
  row: { flexDirection: 'row', justifyContent: 'space-between', gap: 16, paddingVertical: 4 },
  rowLarge: { flexDirection: 'column', gap: 2 },
  label: { fontSize: 16, lineHeight: 22 },
  value: { flexDirection: 'row', alignItems: 'center', gap: 8, flexShrink: 1 },
  valueText: { fontSize: 16, lineHeight: 22, fontWeight: '600', flexShrink: 1 },
  dot: { width: 10, height: 10, borderRadius: 5 },
});
