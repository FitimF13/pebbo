import type { ReactNode, Ref } from 'react';
import {
  ActivityIndicator,
  StyleSheet,
  Text,
  TextInput,
  View,
  type StyleProp,
  type TextInputInstance,
  type TextInputProps,
  type TextProps,
  type ViewStyle,
} from 'react-native';
import type { Expression } from '@pebbo/contracts';
import { useLargeText } from '../accessibility';
import { useLocalisation, useStrings } from '../i18n';
import { radius, TOUCH, useTheme } from '../theme';
import { Face } from './Face';
import { Icon } from './Icons';
import { NativeButton } from './NativeButton';

/**
 * Text of the app itself. It tells the screen reader its language, so German is not read with an
 * English voice. Texts of the person or of Pebbo use React Native's `Text` instead.
 */
export function AppText(props: TextProps) {
  const { language } = useLocalisation();
  return <Text accessibilityLanguage={language} {...props} />;
}

export function Card({ children, style }: { children: ReactNode; style?: StyleProp<ViewStyle> }) {
  const theme = useTheme();
  return <View style={[styles.card, { backgroundColor: theme.card, borderColor: theme.cardBorder }, style]}>{children}</View>;
}

export function Muted({ children, centred = false }: { children: ReactNode; centred?: boolean }) {
  const theme = useTheme();
  return <AppText style={[styles.muted, { color: theme.muted }, centred && styles.centred]}>{children}</AppText>;
}

export function Title({ children, centred = false }: { children: ReactNode; centred?: boolean }) {
  const theme = useTheme();
  return (
    <AppText accessibilityRole="header" style={[styles.title, { color: theme.text }, centred && styles.centred]}>
      {children}
    </AppText>
  );
}

/** A heading above a group of settings. */
export function SectionTitle({ children }: { children: ReactNode }) {
  const theme = useTheme();
  return (
    <AppText accessibilityRole="header" style={[styles.section, { color: theme.muted }]}>
      {children}
    </AppText>
  );
}

interface Action {
  label: string;
  onPress(): void;
  disabled?: boolean;
}

/** Something went wrong, with a way out where there is one. With `good`, something went well. */
export function Notice({ children, action, good = false }: { children: ReactNode; action?: Action; good?: boolean }) {
  const theme = useTheme();
  return (
    <View style={[styles.notice, { backgroundColor: good ? theme.soft : theme.danger }]}>
      <AppText accessibilityRole="alert" style={[styles.noticeText, { color: good ? theme.text : theme.dangerText }]}>
        {children}
      </AppText>
      {action && <NativeButton kind="quiet" {...action} />}
    </View>
  );
}

/** What a screen shows instead of its content: nothing there yet, or it could not be loaded. */
export function EmptyState({
  face,
  title,
  text,
  action,
}: {
  face: Expression;
  title?: string;
  text: string;
  action?: Action;
}) {
  return (
    <View style={styles.empty}>
      <Face expression={face} size={120} />
      {title && <Title centred>{title}</Title>}
      <Muted centred>{text}</Muted>
      {action && <NativeButton kind="quiet" {...action} />}
    </View>
  );
}

export function Loading() {
  const theme = useTheme();
  const strings = useStrings();
  return (
    <View accessible accessibilityLabel={strings.common.loading} accessibilityState={{ busy: true }} style={styles.empty}>
      <ActivityIndicator color={theme.accent} />
    </View>
  );
}

/** Something Pebbo did, as a small confirmation. */
export function Done({ children }: { children: string }) {
  const theme = useTheme();
  return (
    <View style={[styles.done, { backgroundColor: theme.soft }]}>
      <Icon name="check" color={theme.success} size={16} />
      <Text style={[styles.doneText, { color: theme.text }]}>{children}</Text>
    </View>
  );
}

/** A label and its value, read as one. With large text the value gets its own line. */
export function Row({ label, value, dot }: { label: string; value: string; dot?: string }) {
  const theme = useTheme();
  const large = useLargeText();
  return (
    <View accessible accessibilityLabel={`${label}: ${value}`} style={[styles.row, large && styles.rowLarge]}>
      <AppText style={[styles.rowLabel, { color: theme.muted }]}>{label}</AppText>
      <View style={styles.rowValue}>
        {dot && <View style={[styles.dot, { backgroundColor: dot }]} />}
        <Text selectable style={[styles.rowText, { color: theme.text, textAlign: large ? 'left' : 'right' }]}>
          {value}
        </Text>
      </View>
    </View>
  );
}

/** A labelled input. */
export function Field({ label, hint, style, ref, ...props }: TextInputProps & { label: string; hint?: string; ref?: Ref<TextInputInstance> }) {
  const theme = useTheme();
  return (
    <View style={styles.field}>
      {/* The input carries the label for the screen reader, so it is not read twice. */}
      <View accessibilityElementsHidden importantForAccessibility="no-hide-descendants" style={styles.fieldLabels}>
        <AppText style={[styles.fieldLabel, { color: theme.text }]}>{label}</AppText>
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
  card: { borderRadius: radius.card, borderCurve: 'continuous', borderWidth: StyleSheet.hairlineWidth, padding: 16, gap: 10 },
  muted: { fontSize: 15, lineHeight: 21 },
  centred: { textAlign: 'center' },
  title: { fontSize: 24, lineHeight: 30, fontWeight: '700', letterSpacing: -0.3 },
  section: { fontSize: 14, lineHeight: 20, fontWeight: '600', marginTop: 12, marginHorizontal: 16 },
  notice: { borderRadius: radius.field, borderCurve: 'continuous', padding: 14, gap: 12, alignItems: 'flex-start' },
  noticeText: { fontSize: 15, lineHeight: 21 },
  empty: { flexGrow: 1, alignItems: 'center', justifyContent: 'center', gap: 14, paddingHorizontal: 24, paddingVertical: 40 },
  done: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    paddingHorizontal: 12,
    paddingVertical: 7,
    borderRadius: radius.bubble,
  },
  doneText: { fontSize: 14, lineHeight: 19, flexShrink: 1 },
  row: { flexDirection: 'row', justifyContent: 'space-between', gap: 16, paddingVertical: 4 },
  rowLarge: { flexDirection: 'column', gap: 2 },
  rowLabel: { fontSize: 16, lineHeight: 22, flexShrink: 1 },
  rowValue: { flexDirection: 'row', alignItems: 'center', gap: 8, flexShrink: 1 },
  rowText: { fontSize: 16, lineHeight: 22, fontWeight: '600', flexShrink: 1 },
  dot: { width: 10, height: 10, borderRadius: 5 },
  field: { gap: 6 },
  fieldLabels: { gap: 1 },
  fieldLabel: { fontSize: 15, lineHeight: 20, fontWeight: '600' },
  input: {
    minHeight: TOUCH,
    borderWidth: StyleSheet.hairlineWidth,
    borderRadius: radius.field,
    borderCurve: 'continuous',
    paddingHorizontal: 14,
    paddingVertical: 12,
    fontSize: 17,
  },
});
