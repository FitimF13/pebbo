import type { ReactNode } from 'react';
import { StyleSheet, View } from 'react-native';
import { useStrings } from '../i18n';
import { usePebbos } from '../pebbos';
import { column, TOUCH, useTheme } from '../theme';
import { Choice } from './Choice';
import { NativeButton } from './NativeButton';
import { AppText } from './ui';

/** A line at the bottom of every tab. */
function Bar({ children }: { children: ReactNode }) {
  const theme = useTheme();
  return (
    <View style={[styles.bar, { backgroundColor: theme.card, borderColor: theme.cardBorder }]}>
      <View style={styles.content}>{children}</View>
    </View>
  );
}

/** Which Pebbo is shown, and a tap to another. Only with several, because one alone cannot be mixed up. */
export function PebboBar() {
  const { pebbos: texts } = useStrings();
  const pebbos = usePebbos();
  if (!pebbos || pebbos.names.length < 2) return null;
  return (
    <Bar>
      <View style={styles.choice}>
        <Choice label={texts.shown} values={pebbos.names} selected={pebbos.shown} onChange={pebbos.select} />
      </View>
    </Bar>
  );
}

/** Says on every screen of the demo that it is one, with the way out. */
export function DemoBar({ leave }: { leave(): void }) {
  const theme = useTheme();
  const { demo } = useStrings();
  return (
    <Bar>
      {/* With large text the button moves below the sentence. */}
      <AppText style={[styles.text, { color: theme.text }]}>{demo.bar}</AppText>
      <NativeButton kind="quiet" label={demo.leave} onPress={leave} />
    </Bar>
  );
}

const styles = StyleSheet.create({
  bar: { borderTopWidth: StyleSheet.hairlineWidth },
  content: {
    ...column,
    flexDirection: 'row',
    flexWrap: 'wrap',
    alignItems: 'center',
    columnGap: 12,
    rowGap: 4,
    paddingHorizontal: 16,
    paddingVertical: 6,
  },
  choice: { flexGrow: 1, minHeight: TOUCH, justifyContent: 'center' },
  text: { flexGrow: 1, flexShrink: 1, flexBasis: 150, fontSize: 15, lineHeight: 20, fontWeight: '600' },
});
