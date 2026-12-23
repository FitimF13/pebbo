import type { ReactNode } from 'react';
import { ActivityIndicator, StyleSheet, Text, View, type StyleProp, type TextProps, type ViewStyle } from 'react-native';
import type { Expression } from '@pebbo/contracts';
import { useLocalisation, useStrings } from '../i18n';
import { radius, useTheme } from '../theme';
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

/** Something went wrong, with a way out where there is one. */
export function Notice({ children, action }: { children: ReactNode; action?: { label: string; onPress(): void } }) {
  const theme = useTheme();
  return (
    <View style={[styles.notice, { backgroundColor: theme.danger }]}>
      <AppText accessibilityRole="alert" style={[styles.noticeText, { color: theme.dangerText }]}>
        {children}
      </AppText>
      {action && <NativeButton kind="quiet" label={action.label} onPress={action.onPress} />}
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
  action?: { label: string; onPress(): void };
}) {
  return (
    <View style={styles.empty}>
      <Face expression={face} size={120} />
      {title && <Title centred>{title}</Title>}
      <Muted centred>{text}</Muted>
      {action && <NativeButton kind="quiet" label={action.label} onPress={action.onPress} />}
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
});
