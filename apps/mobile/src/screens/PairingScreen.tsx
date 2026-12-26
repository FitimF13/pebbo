import { useEffect, useRef, useState } from 'react';
import { Alert, KeyboardAvoidingView, ScrollView, StyleSheet, View, type TextInputInstance } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import * as Haptics from 'expo-haptics';
import type { PairingTarget } from '@pebbo/contracts';
import { announce } from '../accessibility';
import type { Fetch } from '../api/client';
import { Face } from '../components/Face';
import { NativeButton } from '../components/NativeButton';
import { AppText, Card, Field, Muted, Notice, Title } from '../components/ui';
import { errorCode, type ErrorCode } from '../errors';
import { useLatestStrings, useStrings } from '../i18n';
import type { Strings } from '../i18n/de';
import { confirmPairing, dropPairing, isAttemptWith, pairPhone, UnconfirmedPairing, type Credentials } from '../pairing';
import type { PairedPebbo, Place } from '../pebbos';
import { column, radius, useTheme } from '../theme';

export type NoticeReason = keyof Strings['notices'];

/** An object, so the same reason given again is also said again. */
export interface PairingNotice {
  reason: NoticeReason;
  /** The screen reader has said it before, so it is only shown. */
  said?: boolean;
}

interface Props {
  /** Address and code from a scanned QR code. */
  target: PairingTarget | undefined;
  /** Why the app is back at pairing, for example because Pebbo did not confirm an unpairing. */
  notice: PairingNotice | undefined;
  fetch: Fetch;
  /** Where the access is stored. */
  place: Place;
  /** The name of a Pebbo this phone is already paired with at an address. */
  nameAt(address: string): string | undefined;
  onPaired(pebbo: PairedPebbo): void;
  onDemo(): void;
  /** The Pebbo to go back to, if there is one. A pairing that is not confirmed yet stays stored. */
  back: { name: string; leave(unconfirmed?: PairedPebbo): void } | undefined;
}

export function PairingScreen({ target, notice, fetch, place: free, nameAt, onPaired, onDemo, back }: Props) {
  const theme = useTheme();
  const strings = useStrings();
  const texts = strings.pairing;
  // The same one until this screen is left, also if another gets free meanwhile.
  const [place] = useState(free);
  const { store } = place;
  const [address, setAddress] = useState(target?.address ?? '');
  const [code, setCode] = useState(target?.code ?? '');
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorCode>();
  const [unconfirmed, setUnconfirmed] = useState<UnconfirmedPairing>();
  const codeInput = useRef<TextInputInstance>(null);
  const nameInput = useRef<TextInputInstance>(null);
  const latest = useLatestStrings();
  const latestTarget = useRef(target);
  latestTarget.current = target;
  const left = useRef(false);

  useEffect(() => {
    left.current = false;
    return () => {
      left.current = true;
    };
  }, []);

  useEffect(() => {
    if (!target) return;
    setAddress(target.address);
    setCode(target.code);
    setError(undefined);
    announce(latest.current.pairing.scanned);
  }, [target, latest]);

  useEffect(() => {
    if (notice && !notice.said) announce(latest.current.notices[notice.reason]);
  }, [notice, latest]);

  const ready = address.trim() !== '' && code.length === 6 && !busy;
  // The code was used up by the first attempt. With another one, a new attempt begins.
  const checking = unconfirmed !== undefined && isAttemptWith(unconfirmed.target, { address, code });

  function submit() {
    if (!ready) return;
    const known = checking ? undefined : nameAt(address);
    if (known === undefined) return void attempt();
    // Two networks can give their Pebbos the same address, so only the person can tell.
    Alert.alert(strings.pebbos.sameTitle, strings.pebbos.same(known), [
      { text: strings.common.cancel, style: 'cancel' },
      { text: texts.submit, onPress: () => void attempt() },
    ]);
  }

  async function attempt() {
    setBusy(true);
    setError(undefined);
    try {
      if (unconfirmed && !checking) {
        await dropPairing(unconfirmed, { fetch, store });
        setUnconfirmed(undefined);
      }
      const credentials = await (checking
        ? confirmPairing(unconfirmed, { fetch, store })
        : pairPhone(
            {
              address,
              code,
              name: name.trim() || texts.defaultName,
              // Whoever changed the address may reach another Pebbo than the one in the QR code.
              identity: target && isAttemptWith(target, { address, code }) ? target.identity : undefined,
            },
            { fetch, store },
          ));
      void Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
      announce(latest.current.pairing.done(credentials.person.name));
      onPaired({ ...place, credentials });
    } catch (cause) {
      const pending = cause instanceof UnconfirmedPairing ? cause : undefined;
      // The demo was opened in the same moment. It must not hear of an attempt that failed.
      if (left.current) {
        if (pending) void dropPairing(pending, { fetch, store });
        return;
      }
      setBusy(false);
      setUnconfirmed(pending);
      // Another code scanned meanwhile is in the form now, and it is not the one that failed. The
      // same one scanned again is, and every scan is a new object.
      const scanned = latestTarget.current;
      if (scanned && scanned !== target && !isAttemptWith(scanned, { address, code })) return;
      const problem = errorCode(cause);
      void Haptics.notificationAsync(Haptics.NotificationFeedbackType.Error);
      announce(latest.current.errors[problem]);
      setError(problem);
    }
  }

  return (
    <KeyboardAvoidingView behavior="padding" style={[styles.fill, { backgroundColor: theme.background }]}>
      <SafeAreaView style={styles.fill}>
        <ScrollView contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled" keyboardDismissMode="on-drag">
          <View style={styles.hero}>
            <Face expression={target ? 'happy' : 'curious'} size={160} />
            <Title centred>{texts.title}</Title>
            <Muted centred>{target ? texts.scanned : texts.intro}</Muted>
          </View>
          {notice && <Notice>{strings.notices[notice.reason]}</Notice>}
          {!target && (
            <View style={styles.steps}>
              {texts.steps.map((step, index) => (
                <View key={step} accessible accessibilityLabel={`${index + 1}. ${step}`} style={styles.step}>
                  <View style={[styles.number, { backgroundColor: theme.soft }]}>
                    <AppText maxFontSizeMultiplier={1.6} style={[styles.numberText, { color: theme.text }]}>
                      {index + 1}
                    </AppText>
                  </View>
                  <AppText style={[styles.stepText, { color: theme.text }]}>{step}</AppText>
                </View>
              ))}
            </View>
          )}
          <Card style={styles.form}>
            <Field
              label={texts.address}
              value={address}
              onChangeText={setAddress}
              placeholder="192.168.1.20"
              autoCapitalize="none"
              autoCorrect={false}
              inputMode="url"
              returnKeyType="next"
              submitBehavior="submit"
              onSubmitEditing={() => codeInput.current?.focus()}
            />
            <Field
              ref={codeInput}
              label={texts.code}
              hint={texts.codeHint}
              value={code}
              onChangeText={(value) => setCode(value.replace(/\D/g, '').slice(0, 6))}
              placeholder="123456"
              inputMode="numeric"
              textContentType="oneTimeCode"
              autoComplete="one-time-code"
              returnKeyType="next"
              submitBehavior="submit"
              onSubmitEditing={() => nameInput.current?.focus()}
              style={styles.code}
            />
            <Field
              ref={nameInput}
              label={texts.name}
              value={name}
              onChangeText={setName}
              placeholder={texts.defaultName}
              maxLength={40}
              returnKeyType="go"
              onSubmitEditing={submit}
            />
            {error && <Notice>{strings.errors[error]}</Notice>}
            <NativeButton wide label={busy ? texts.busy : checking ? texts.check : texts.submit} disabled={!ready} onPress={submit} />
          </Card>
          <Muted centred>{texts.privacy}</Muted>
          {back && (
            <NativeButton
              kind="quiet"
              wide
              label={strings.pebbos.back(back.name)}
              disabled={busy}
              onPress={() => back.leave(unconfirmed && { ...place, credentials: unconfirmed.credentials })}
            />
          )}
          {!target && !back && (
            <Card>
              <Title>{strings.demo.offerTitle}</Title>
              <Muted>{strings.demo.offer}</Muted>
              {/* An attempt to pair that is not over yet must not end in the middle of the demo. */}
              <NativeButton kind="quiet" wide label={strings.demo.start} disabled={busy || unconfirmed !== undefined} onPress={onDemo} />
            </Card>
          )}
        </ScrollView>
      </SafeAreaView>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  fill: { flex: 1 },
  content: { ...column, padding: 20, gap: 20 },
  hero: { alignItems: 'center', gap: 12, paddingTop: 16 },
  steps: { gap: 12 },
  step: { flexDirection: 'row', alignItems: 'flex-start', gap: 12 },
  number: { minWidth: 28, minHeight: 28, borderRadius: radius.pill, alignItems: 'center', justifyContent: 'center' },
  numberText: { fontSize: 15, fontWeight: '700' },
  stepText: { flex: 1, fontSize: 16, lineHeight: 23, paddingTop: 2 },
  form: { gap: 16 },
  code: { letterSpacing: 6, fontSize: 22, fontVariant: ['tabular-nums'] },
});
