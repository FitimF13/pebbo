import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useI18n } from '../i18n';
import { controlApi, type Memory, type Person } from './api';
import { OwnerField } from './owner';
import { ActionButton, Badge, Entry, Field, FormCard, Panel, RemoveButton } from './ui';
import { useResource, type Run } from './useResource';

const REFRESH_MS = 4000;
/** As long as the core allows. */
const MAX_TEXT = 500;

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
              run={memories.run}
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
              <input value={text} onChange={(event) => setText(event.target.value)} maxLength={MAX_TEXT} placeholder={t.memories.example} />
            </Field>
          </FormCard>
        </>
      )}
    </Panel>
  );
}

function MemoryGroup({ name, items, run }: { name: string; items: Memory[]; run: Run }) {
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
            <MemoryEntry key={memory.id} memory={memory} question={questionFor(memory)} run={run} />
          ))}
        </ul>
      )}
    </section>
  );
}

function MemoryEntry({ memory, question, run }: { memory: Memory; question: string; run: Run }) {
  const { t } = useI18n();
  /** What the person typed, for the entry as it was shown. `seen` is missing after a refusal. */
  const [edit, setEdit] = useState<{ seen?: Memory; text: string }>();
  const sending = useRef(false);
  const [busy, setBusy] = useState(false);
  const summary = memory.kind === 'summary';

  // After a refusal the entry shows how it is now. Saving again is a decision about that one.
  useEffect(() => {
    if (edit && !edit.seen) setEdit({ ...edit, seen: memory });
  }, [edit, memory]);

  async function save(event: FormEvent) {
    event.preventDefault();
    const text = edit?.text.trim();
    const seen = edit?.seen;
    // A second click must not send the same version twice: the core would refuse it as changed.
    if (!seen || !text || sending.current) return;
    sending.current = true;
    setBusy(true);
    const worked = await run(() => controlApi.updateMemory(seen, text), t.memories.changed);
    sending.current = false;
    setBusy(false);
    setEdit((current) => (worked || !current ? undefined : { text: current.text }));
  }

  return (
    <Entry
      title={memory.text}
      badge={
        summary ? (
          // Only summaries that quote the person are still used, see decision 101.
          <Badge>{memory.source === 'quoted' ? t.memories.summary : t.memories.unusedSummary}</Badge>
        ) : memory.source === 'learned' ? (
          <Badge>{t.memories.learned}</Badge>
        ) : undefined
      }
      actions={
        <>
          {!summary && (
            <ActionButton
              label={edit ? t.common.cancel : t.memories.change}
              item={memory.text}
              expanded={edit !== undefined}
              onClick={() => setEdit(edit ? undefined : { seen: memory, text: memory.text })}
            />
          )}
          <RemoveButton
            label={t.common.delete}
            item={memory.text}
            question={question}
            onRemove={() => run(() => controlApi.deleteMemory(memory.id), t.memories.deleted)}
          />
        </>
      }
    >
      {edit && (
        <form className="inline-form" aria-busy={busy} onSubmit={(event) => void save(event)}>
          <input
            aria-label={t.memories.changedText}
            value={edit.text}
            onChange={(event) => setEdit({ ...edit, text: event.target.value })}
            maxLength={MAX_TEXT}
            autoFocus
          />
          <button type="submit" className="button button-primary" disabled={!edit.text.trim()} aria-disabled={busy}>
            {busy ? t.common.working : t.common.save}
          </button>
        </form>
      )}
    </Entry>
  );
}
