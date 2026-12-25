import { useEffect, useRef, useState, type Ref } from 'react';
import { KeyboardAvoidingView, ScrollView, StyleSheet, TextInput, View, type TextInputInstance, type TextInputProps } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import * as Haptics from 'expo-haptics';
import type { PairingTarget } from '@pebbo/contracts';
import { announce } from '../accessibility';
import type { Fetch } from '../api/client';
import { Face } from '../components/Face';
import { NativeButton } from '../components/NativeButton';
import { AppText, Card, Muted, Notice, Title } from '../components/ui';
import { errorCode, type ErrorCode } from '../errors';
import { useLatestStrings, useStrings } from '../i18n';
import type { Strings } from '../i18n/de';
import { confirmPairing, dropPairing, isAttemptWith, pairPhone, UnconfirmedPairing, type Credentials } from '../pairing';
import type { ValueStore } from '../storage';
import { column, radius, TOUCH, useTheme } from '../theme';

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
  /** Why the app is back at pairing, for example because the phone was removed. */
  notice: PairingNotice | undefined;
  fetch: Fetch;
  store: ValueStore;
  onPaired(credentials: Credentials): void;
  onDemo(): void;
}

export function PairingScreen({ target, notice, fetch, store, onPaired, onDemo }: Props) {
  const theme = useTheme();
  const strings = useStrings();
  const texts = strings.pairing;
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

  async function submit() {
    if (!ready) return;
    setBusy(true);
    setError(undefined);
    try {
      if (unconfirmed && !checking) {
        await dropPairing(unconfirmed, { fetch, store });
        setUnconfirmed(undefined);
      }
      const credentials = await (checking
        ? confirmPairing(unconfirmed, { fetch, store })
        : pairPhone({ address, code, name: name.trim() || texts.defaultName }, { fetch, store }));
      void Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success);
      announce(latest.current.pairing.done(credentials.person.name));
      onPaired(credentials);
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
              onSubmitEditing={() => void submit()}
            />
            {error && <Notice>{strings.errors[error]}</Notice>}
            <NativeButton wide label={busy ? texts.busy : checking ? texts.check : texts.submit} disabled={!ready} onPress={() => void submit()} />
          </Card>
          <Muted centred>{texts.privacy}</Muted>
          {!target && (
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

function Field({ label, hint, style, ref, ...props }: TextInputProps & { label: string; hint?: string; ref?: Ref<TextInputInstance> }) {
  const theme = useTheme();
  return (
    <View style={styles.field}>
      {/* The input carries the label for the screen reader, so it is not read twice. */}
      <View accessibilityElementsHidden importantForAccessibility="no-hide-descendants" style={styles.labels}>
        <AppText style={[styles.label, { color: theme.text }]}>{label}</AppText>
        {hint && <Muted>{hint}</Muted>}
      </View>
      <TextInput
        ref={ref}
        accessibilityLabel={label}
        {...(hint ? { accessibilityHint: hint } : {})}
        placeholderTextColor={theme.muted}
        selectionColor={theme.accent}
        keyboardAppearance={theme.dark ? 'dark' : 'light'}
        style={[styles.input, { color: theme.text, backgroundColor: theme.background, borderColor: theme.muted }, style]}
        {...props}
      />
    </View>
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
  field: { gap: 6 },
  labels: { gap: 1 },
  label: { fontSize: 15, lineHeight: 20, fontWeight: '600' },
  input: {
    minHeight: TOUCH,
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radius.field,
    borderCurve: 'continuous',
    paddingHorizontal: 14,
    paddingVertical: 12,
    fontSize: 17,
  },
  code: { letterSpacing: 6, fontSize: 22, fontVariant: ['tabular-nums'] },
});
