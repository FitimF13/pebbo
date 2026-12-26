import { StyleSheet, Text, View } from 'react-native';
import { useLocalisation } from '../i18n';
import { useNotifications } from '../notifications';
import { useTheme } from '../theme';
import { NativeButton } from './NativeButton';
import { AppText, Card, Notice } from './ui';

/** Reminders that are due now, until the person has seen them. */
export function DueReminders() {
  const theme = useTheme();
  const { strings, due } = useLocalisation();
  const { pending, acknowledge, problem } = useNotifications();
  if (pending.length === 0) return null;
  return (
    <Card style={[styles.card, { borderColor: theme.glowStrong }]}>
      <AppText accessibilityRole="header" style={[styles.title, { color: theme.muted }]}>
        {strings.due.title(pending.length)}
      </AppText>
      {pending.map((notification) => (
        <View key={notification.id} accessible accessibilityLabel={`${notification.text}, ${due(notification.due_at)}`}>
          <Text style={[styles.text, { color: theme.text }]}>{notification.text}</Text>
          <Text style={[styles.time, { color: theme.muted }]}>{due(notification.due_at)}</Text>
        </View>
      ))}
      {problem && <Notice>{strings.errors[problem]}</Notice>}
      <NativeButton label={strings.due.seen} onPress={acknowledge} />
    </Card>
  );
}

const styles = StyleSheet.create({
  card: { borderWidth: 2, alignItems: 'flex-start' },
  title: { fontSize: 14, lineHeight: 19, fontWeight: '600' },
  text: { fontSize: 17, lineHeight: 23, fontWeight: '600' },
  time: { fontSize: 14, lineHeight: 19 },
});
