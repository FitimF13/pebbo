import { useCallback, useState } from 'react';
import type { AppReminder } from '@pebbo/contracts';
import { Choice } from '../components/Choice';
import { DueReminders } from '../components/DueReminders';
import { useLocalisation } from '../i18n';
import { useSession } from '../session';
import { ListScreen } from './ListScreen';
import { RoutineList } from './RoutineList';

/** What Pebbo will do later: once, or again and again. Both share a tab, because phones show five at most. */
export function RemindersScreen() {
  const { client } = useSession();
  const { strings, due } = useLocalisation();
  const [area, setArea] = useState(0);
  const load = useCallback(() => client.reminders(), [client]);
  const header = (
    <>
      <DueReminders />
      <Choice
        label={strings.routines.areas}
        values={[strings.tabs.reminders, strings.routines.title]}
        selected={area}
        onChange={setArea}
      />
    </>
  );
  if (area === 1) return <RoutineList header={header} />;
  return (
    <ListScreen<AppReminder>
      load={load}
      toItem={(reminder) => ({ id: reminder.id, title: reminder.text, meta: due(reminder.due_at) })}
      remove={(reminder) => client.cancelReminder(reminder.id)}
      area="reminders"
      header={header}
    />
  );
}
