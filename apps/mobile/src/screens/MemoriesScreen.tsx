import { useCallback, useState } from 'react';
import type { AppMemory } from '@pebbo/contracts';
import { Choice } from '../components/Choice';
import { Muted } from '../components/ui';
import { useStrings } from '../i18n';
import type { Strings } from '../i18n/de';
import { useSession } from '../session';
import { EntryList } from './EntryList';
import { ListScreen } from './ListScreen';

/** As long as the core allows (core/src/pebbo/control_api.py). */
const MAX_TEXT = 500;

function origin({ kind, source }: AppMemory, origins: Strings['memories']['origins']): string {
  // Only summaries in the person's own words are still used (decision 101).
  if (kind === 'summary') return source === 'quoted' ? origins.summary : origins.unusedSummary;
  if (source === 'learned') return origins.learned;
  if (source === 'control centre') return origins.controlCentre;
  return origins.told;
}

/** What Pebbo knows about the person and what it noted for them. Both share a tab, because phones show five at most. */
export function MemoriesScreen() {
  const { client } = useSession();
  const { tabs, lists, memories: texts } = useStrings();
  const [area, setArea] = useState(0);
  const load = useCallback(() => client.memories(), [client]);
  const choice = <Choice label={lists.areas} values={[tabs.memories, lists.title]} selected={area} onChange={setArea} />;
  if (area === 1) return <EntryList header={choice} />;
  return (
    <ListScreen<AppMemory>
      load={load}
      toItem={(memory) => ({ id: memory.id, title: memory.text, meta: origin(memory, texts.origins) })}
      remove={(memory) => client.deleteMemory(memory.id)}
      editing={{
        // A summary holds the person's own words. An older core does not say which version it shows.
        start: ({ kind, version, text }) => (kind === 'summary' || version === undefined ? undefined : { text, day: '' }),
        save: (memory, { text }) => client.changeMemory(memory, text.trim()),
        maxLength: MAX_TEXT,
      }}
      area="memories"
      header={
        <>
          {choice}
          <Muted>{texts.intro}</Muted>
        </>
      }
    />
  );
}
