import { useState } from 'react';
import { useI18n } from '../i18n';
import { controlApi, type Memory, type Person } from './api';
import { OwnerField } from './owner';
import { Badge, Entry, Field, FormCard, Panel, RemoveButton } from './ui';
import { useResource } from './useResource';

const REFRESH_MS = 4000;

/** What Pebbo remembers, grouped by the person it belongs to. */
export function Memories({ people }: { people: Person[] }) {
  const { t } = useI18n();
  const memories = useResource(controlApi.memories, REFRESH_MS);
  const [owner, setOwner] = useState<number | null>(people[0]?.id ?? null);
  const [text, setText] = useState('');
  const groups = [...people.map(({ id, name }) => ({ id, name })), { id: null, name: t.common.household }];

  return (
    <Panel area={t.control.sections.memories.label} resource={memories}>
      {(items) => (
        <>
          {groups.map((group) => (
            <MemoryGroup
              key={group.id ?? 'household'}
              name={group.name}
              items={items.filter((memory) => memory.person_id === group.id)}
              onForget={(memory) => memories.run(() => controlApi.deleteMemory(memory.id), t.memories.deleted)}
            />
          ))}
          <FormCard
            title={t.memories.addTitle}
            submit={t.memories.submit}
            ready={text.trim() !== ''}
            onSubmit={() => memories.run(() => controlApi.addMemory(owner, text.trim()), t.memories.stored)}
            onDone={() => setText('')}
          >
            <OwnerField people={people} value={owner} onChange={setOwner} />
            <Field label={t.memories.entry} grow>
              <input value={text} onChange={(event) => setText(event.target.value)} maxLength={500} placeholder={t.memories.example} />
            </Field>
          </FormCard>
        </>
      )}
    </Panel>
  );
}

function MemoryGroup({ name, items, onForget }: { name: string; items: Memory[]; onForget(memory: Memory): Promise<boolean> }) {
  const { t } = useI18n();
  const quoted = items.some((memory) => memory.kind === 'summary' && memory.source === 'quoted');

  function questionFor(memory: Memory): string {
    const question = t.memories.deleteQuestion(memory.text);
    // The core also stops using summaries that could still quote a deleted fact, see decision 101.
    const withdraws = quoted && memory.person_id !== null && memory.kind !== 'summary';
    return withdraws ? `${question} ${t.memories.withdrawsSummaries}` : question;
  }

  return (
    <section className="group" aria-label={t.memories.group(name)}>
      <h2>{name}</h2>
      {items.length === 0 ? (
        <p className="group-empty">{t.memories.empty}</p>
      ) : (
        <ul className="entries">
          {items.map((memory) => (
            <Entry
              key={memory.id}
              title={memory.text}
              badge={
                memory.kind === 'summary' ? (
                  // Only summaries that quote the person are still used, see decision 101.
                  <Badge>{memory.source === 'quoted' ? t.memories.summary : t.memories.unusedSummary}</Badge>
                ) : memory.source === 'learned' ? (
                  <Badge>{t.memories.learned}</Badge>
                ) : undefined
              }
              actions={
                <RemoveButton
                  label={t.common.delete}
                  item={memory.text}
                  question={questionFor(memory)}
                  onRemove={() => onForget(memory)}
                />
              }
            />
          ))}
        </ul>
      )}
    </section>
  );
}
