import { useCallback } from 'react';
import type { AppMemory } from '@pebbo/contracts';
import { Muted } from '../components/ui';
import { useStrings } from '../i18n';
import type { Strings } from '../i18n/de';
import { useSession } from '../session';
import { ListScreen } from './ListScreen';

function origin(memory: AppMemory, origins: Strings['memories']['origins']): string {
  if (memory.kind === 'summary') return origins.summary;
  if (memory.source === 'learned') return origins.learned;
  if (memory.source === 'control centre') return origins.controlCentre;
  return origins.told;
}

export function MemoriesScreen() {
  const { client } = useSession();
  const { memories: texts } = useStrings();
  const load = useCallback(() => client.memories(), [client]);
  return (
    <ListScreen<AppMemory>
      load={load}
      toItem={(memory) => ({ id: memory.id, title: memory.text, meta: origin(memory, texts.origins) })}
      remove={(memory) => client.deleteMemory(memory.id)}
      texts={texts}
      header={<Muted>{texts.intro}</Muted>}
    />
  );
}
