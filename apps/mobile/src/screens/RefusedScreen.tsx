import { useEffect, useMemo, useRef, useState } from 'react';
import { Alert, ScrollView, StyleSheet, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { announce } from '../accessibility';
import { createClient } from '../api/client';
import { PebboBar } from '../components/Bars';
import { Face } from '../components/Face';
import { NativeButton } from '../components/NativeButton';
import { Muted, Notice, Title } from '../components/ui';
import { errorCode, type ErrorCode } from '../errors';
import { useLatestStrings, useStrings } from '../i18n';
import { forgetCredentials, unpairPhone } from '../pairing';
import { usePebbos, type PairedPebbo } from '../pebbos';
import { Way, type WayParts } from '../relay/way';
import { column, useTheme } from '../theme';

interface Props {
  pebbo: PairedPebbo;
  services: WayParts;
  /** It knows this phone after all. */
  onAccepted(): void;
  /** The person removed the pairing. `told`: whether the core confirmed it. */
  onRemoved(told: boolean): void;
  /** It said over the relay that the pairing is over. The access is deleted. */
  onEnded(): void;
}

/**
 * The Pebbo at the stored address refused this phone (decision 170). It can be another one that has the
 * same address in another Wi-Fi, so the access stays until the person decides. Nothing of the pairing but
 * its name is shown, and nothing is asked without a tap.
 */
export function RefusedScreen({ pebbo: { credentials, store }, services, onAccepted, onRemoved, onEnded }: Props) {
  const theme = useTheme();
  const strings = useStrings();
  const latest = useLatestStrings();
  const pebbos = usePebbos();
  const way = useMemo(() => new Way(credentials, credentials.relay, services), [credentials, services]);
  const client = useMemo(() => createClient({ ...credentials, fetch: way.fetch }), [credentials, way]);
  const [busy, setBusy] = useState<'retry' | 'remove'>();
  const [error, setError] = useState<ErrorCode>();
  const left = useRef(false);
  const texts = strings.refused;
  const name = pebbos?.names[pebbos.shown] ?? '';

  useEffect(() => {
    left.current = false;
    announce(latest.current.refused.text);
    return () => {
      left.current = true;
    };
  }, [latest]);

  useEffect(() => () => way.close(), [way]);

  function failed(cause: unknown) {
    if (left.current) return;
    const code = errorCode(cause);
    setBusy(undefined);
    // The refusal stands there already.
    setError(code === 'unpaired' ? undefined : code);
    announce(code === 'unpaired' ? latest.current.refused.text : latest.current.errors[code]);
  }

  async function retry() {
    setBusy('retry');
    setError(undefined);
    try {
      way.unsure();
      await client.me();
    } catch (cause) {
      if (errorCode(cause) === 'ended' && !left.current) {
        await forgetCredentials(store, credentials.token).catch(() => undefined);
        onEnded();
        return;
      }
      failed(cause);
      return;
    }
    if (!left.current) announce(latest.current.settings.connected);
    onAccepted();
  }

  async function remove() {
    // The question can still be open when this screen is gone.
    if (left.current) return;
    setBusy('remove');
    setError(undefined);
    try {
      onRemoved(await unpairPhone(client.unpair, store, credentials.token));
    } catch (cause) {
      failed(cause);
    }
  }

  function confirmRemove() {
    Alert.alert(texts.removeTitle(name), texts.removeText, [
      { text: strings.common.cancel, style: 'cancel' },
      { text: texts.remove, style: 'destructive', onPress: () => void remove() },
    ]);
  }

  return (
    <SafeAreaView style={[styles.fill, { backgroundColor: theme.background }]}>
      <ScrollView contentContainerStyle={styles.content}>
        <View style={styles.hero}>
          <Face expression="sad" size={120} />
          <Title centred>{name}</Title>
        </View>
        <Notice>{texts.text}</Notice>
        <Muted>{texts.more}</Muted>
        {error && <Notice>{strings.errors[error]}</Notice>}
        <NativeButton
          wide
          label={busy === 'retry' ? strings.common.loading : texts.retry}
          disabled={busy !== undefined}
          onPress={() => void retry()}
        />
        {pebbos?.add ? (
          <NativeButton kind="quiet" wide label={strings.pebbos.add} disabled={busy !== undefined} onPress={pebbos.add} />
        ) : (
          <Muted>{strings.pebbos.full}</Muted>
        )}
        <NativeButton
          kind="danger"
          wide
          label={busy === 'remove' ? strings.settings.unpairing : texts.remove}
          disabled={busy !== undefined}
          onPress={confirmRemove}
        />
      </ScrollView>
      <PebboBar />
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  fill: { flex: 1 },
  content: { ...column, padding: 20, gap: 16, flexGrow: 1, justifyContent: 'center' },
  hero: { alignItems: 'center', gap: 12 },
});
