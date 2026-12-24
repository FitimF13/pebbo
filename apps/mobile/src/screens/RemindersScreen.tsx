import { useCallback } from 'react';
import type { AppReminder } from '@pebbo/contracts';
import { DueReminders } from '../components/DueReminders';
import { useLocalisation } from '../i18n';
import { useSession } from '../session';
import { ListScreen } from './ListScreen';

export function RemindersScreen() {
  const { client } = useSession();
  const { strings, due } = useLocalisation();
  const load = useCallback(() => client.reminders(), [client]);
  return (
    <ListScreen<AppReminder>
      load={load}
      toItem={(reminder) => ({ id: reminder.id, title: reminder.text, meta: due(reminder.due_at) })}
      remove={(reminder) => client.cancelReminder(reminder.id)}
      texts={strings.reminders}
      header={<DueReminders />}
    />
  );
}
