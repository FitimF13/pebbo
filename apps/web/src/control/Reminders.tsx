import { useI18n } from '../i18n';
import { controlApi, type Person } from './api';
import { ownerName } from './owner';
import { Entry, FaceNote, Panel, RemoveButton } from './ui';
import { useResource } from './useResource';

const REFRESH_MS = 4000;

export function Reminders({ people }: { people: Person[] }) {
  const { language, t, format } = useI18n();
  const reminders = useResource(controlApi.reminders, REFRESH_MS);
  return (
    <Panel area={t.control.sections.reminders.label} resource={reminders}>
      {(items) =>
        items.length === 0 ? (
          <FaceNote face="happy" title={t.reminders.emptyTitle}>
            {t.reminders.empty}
          </FaceNote>
        ) : (
          <ul className="entries" aria-label={t.reminders.list}>
            {items.map((reminder) => (
              <Entry
                key={reminder.id}
                title={reminder.text}
                actions={
                  <RemoveButton
                    label={t.common.delete}
                    item={reminder.text}
                    question={t.reminders.deleteQuestion(reminder.text)}
                    onRemove={() => reminders.run(() => controlApi.cancelReminder(reminder.id), t.common.deleted)}
                  />
                }
              >
                <p className="entry-meta">
                  {/* The core words the time in German, exactly as Pebbo says it. */}
                  {ownerName(people, reminder.person_id, t)} · {language === 'de' ? reminder.due_text : format.moment(reminder.due_at)}
                </p>
              </Entry>
            ))}
          </ul>
        )
      }
    </Panel>
  );
}
