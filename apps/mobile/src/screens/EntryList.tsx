/** The person's own lists, tasks and plans (decision 182): see them, tick them off, change and remove them. */
import { useCallback, type ReactNode } from 'react';
import type { AppListEntry } from '@pebbo/contracts';
import { Muted } from '../components/ui';
import { useLocalisation } from '../i18n';
import { readDay, typedDay } from '../i18n/language';
import { useSession } from '../session';
import { ListScreen } from './ListScreen';

/** As long as the core allows (core/src/pebbo/lists.py). */
const MAX_TEXT = 300;

/** What is still open first, and each list in one piece. Both in the order in which they were noted. */
function inOrder(entries: AppListEntry[]): AppListEntry[] {
  const lists = [...new Set(entries.map(({ list }) => list))];
  const place = ({ done, list }: AppListEntry) => (done ? lists.length : 0) + lists.indexOf(list);
  return [...entries].sort((a, b) => place(a) - place(b));
}

export function EntryList({ header }: { header: ReactNode }) {
  const { client } = useSession();
  const { language, strings, day } = useLocalisation();
  const texts = strings.lists;
  const load = useCallback(async () => inOrder(await client.lists()), [client]);
  return (
    <ListScreen<AppListEntry>
      load={load}
      toItem={({ id, text, kind, list, due, done }) => ({
        id,
        title: text,
        meta: [done && texts.done, list ? texts.named(texts.kinds[kind], list) : texts.kinds[kind], due && texts.due(day(due))]
          .filter(Boolean)
          .join(' · '),
      })}
      step={(entry) => ({
        label: entry.done ? texts.reopen : texts.tick,
        run: () => client.changeListEntry(entry, { done: !entry.done }),
        done: entry.done ? texts.reopened : texts.ticked,
      })}
      editing={{
        start: ({ text, due }) => ({ text, day: typedDay(due, language) }),
        problem: (draft) => (readDay(draft.day) === undefined ? texts.dayWrong : undefined),
        save: (entry, draft) => client.changeListEntry(entry, { text: draft.text.trim(), due: readDay(draft.day) ?? null }),
        maxLength: MAX_TEXT,
        day: { label: texts.day, hint: texts.dayHint },
      }}
      remove={(entry) => client.removeListEntry(entry)}
      area="lists"
      header={
        <>
          {header}
          <Muted>{texts.intro}</Muted>
        </>
      }
    />
  );
}
