import { StyleSheet, View } from 'react-native';
import { useStrings } from '../i18n';
import { column, useTheme } from '../theme';
import { NativeButton } from './NativeButton';
import { AppText } from './ui';

/** Says on every screen of the demo that it is one, with the way out. */
export function DemoBar({ leave }: { leave(): void }) {
  const theme = useTheme();
  const { demo } = useStrings();
  return (
    <View style={[styles.bar, { backgroundColor: theme.card, borderColor: theme.cardBorder }]}>
      {/* With large text the button moves below the sentence. */}
      <View style={styles.content}>
        <AppText style={[styles.text, { color: theme.text }]}>{demo.bar}</AppText>
        <NativeButton kind="quiet" label={demo.leave} onPress={leave} />
      </View>
    </View>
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
  text: { flexGrow: 1, flexShrink: 1, flexBasis: 150, fontSize: 15, lineHeight: 20, fontWeight: '600' },
});
