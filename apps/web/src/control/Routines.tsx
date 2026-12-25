import { useState } from 'react';
import { useI18n, type Messages } from '../i18n';
import { Icon } from '../icons';
import type { Person } from './api';
import { ownerName } from './owner';
import { daysOf, routinesApi, type Routine, type RoutineRun, type RoutineStep } from './routinesApi';
import { ActionButton, Badge, CoreText, Entry, FaceNote, Panel, RemoveButton, type Tone } from './ui';
import { useResource, type Run } from './useResource';

const REFRESH_MS = 4000;
const SHOWN_RUNS = 10;

const readRoutines = async () => {
  const [routines, runs] = await Promise.all([routinesApi.routines(), routinesApi.runs()]);
  return { routines, runs };
};

function statusOf(routine: Routine, t: Messages): { text: string; tone: Tone } {
  if (routine.status === 'active') return { text: t.routines.status.active, tone: 'good' };
  if (routine.status === 'paused') return { text: t.routines.status.paused, tone: 'plain' };
  return routine.waiting_for_owner
    ? { text: t.routines.status.waiting, tone: 'notice' }
    : { text: t.routines.status.draft, tone: 'plain' };
}

/** Routines taught by talking to Pebbo: pause, resume, approve, try, delete and the run log. */
export function Routines({ people }: { people: Person[] }) {
  const { t } = useI18n();
  const resource = useResource(readRoutines, REFRESH_MS);
  return (
    <Panel area={t.control.sections.routines.label} resource={resource}>
      {({ routines, runs }) => (
        <>
          {t.routines.germanNote && routines.length > 0 && <p className="hint">{t.routines.germanNote}</p>}
          {routines.length === 0 ? (
            <FaceNote face="curious" title={t.routines.emptyTitle}>
              {t.routines.empty}
            </FaceNote>
          ) : (
            <ul className="entries" aria-label={t.routines.list}>
              {routines.map((routine) => (
                <RoutineEntry
                  // Another routine can have the number of a deleted one.
                  key={`${routine.id}-${routine.created_at}`}
                  routine={routine}
                  owner={ownerName(people, routine.person_id, t)}
                  runs={runs.filter((run) => run.routine_id === routine.id).slice(0, SHOWN_RUNS)}
                  run={resource.run}
                />
              ))}
            </ul>
          )}
          <p className="hint">{t.routines.hint}</p>
        </>
      )}
    </Panel>
  );
}

function RoutineEntry({ routine, owner, runs, run }: { routine: Routine; owner: string; runs: RoutineRun[]; run: Run }) {
  const { t, format } = useI18n();
  const [open, setOpen] = useState(false);
  const [answer, setAnswer] = useState<string>();
  const status = statusOf(routine, t);
  const active = routine.status === 'active';
  const days = daysOf(routine);
  const details = [
    owner,
    ...(routine.needs_owner ? [t.routines.needsOwner] : []),
    ...(days ? [days.length === 7 ? t.routines.everyDay : t.routines.onDays(format.weekdays(days))] : []),
    ...(routine.last_run_at ? [t.routines.lastRun(format.dateTime(routine.last_run_at))] : []),
  ];

  return (
    <Entry
      title={routine.name}
      badge={<Badge tone={status.tone}>{status.text}</Badge>}
      actions={
        <>
          {routine.waiting_for_owner && (
            <ActionButton
              kind="primary"
              label={t.routines.approve}
              item={routine.name}
              onClick={() => void run(() => routinesApi.setStatus(routine, 'active'), t.routines.approved(routine.name))}
            />
          )}
          {/* One button for both, so the keyboard focus survives the change. */}
          {(active || routine.status === 'paused') && (
            <ActionButton
              label={active ? t.routines.pause : t.routines.resume}
              item={routine.name}
              onClick={() =>
                void run(
                  () => routinesApi.setStatus(routine, active ? 'paused' : 'active'),
                  active ? t.routines.paused(routine.name) : t.routines.resumed(routine.name),
                )
              }
            />
          )}
          <ActionButton
            label={t.routines.test}
            item={routine.name}
            onClick={() => void run(async () => setAnswer((await routinesApi.test(routine.id)).say), t.routines.tested)}
          />
          <ActionButton label={t.routines.log} item={routine.name} expanded={open} onClick={() => setOpen(!open)} />
          <RemoveButton
            label={t.common.delete}
            item={routine.name}
            question={t.routines.deleteQuestion(routine.name)}
            onRemove={() => run(() => routinesApi.remove(routine), t.common.deleted)}
          />
        </>
      }
    >
      <p>
        <CoreText>{routine.description}</CoreText>
      </p>
      <p className="entry-meta">{details.join(' · ')}</p>
      {answer && (
        <p className="answer">
          <CoreText>{answer}</CoreText>
        </p>
      )}
      {open && <RunLog runs={runs} />}
    </Entry>
  );
}

function RunLog({ runs }: { runs: RoutineRun[] }) {
  const { t, format } = useI18n();
  if (runs.length === 0) return <p className="entry-meta">{t.routines.neverRan}</p>;
  return (
    <ol className="run-log" aria-label={t.routines.log}>
      {runs.map((run) => (
        <li key={run.id}>
          <p>
            <strong>{t.routines.results[run.result]}</strong> · {format.dateTime(run.started_at)} · <CoreText>{run.trigger}</CoreText>
          </p>
          <ul>
            {run.conditions.map((step, index) => (
              <Step key={`condition-${index}`} kind={t.routines.condition} step={step} />
            ))}
            {run.actions.map((step, index) => (
              <Step key={`action-${index}`} kind={t.routines.action} step={step} />
            ))}
          </ul>
        </li>
      ))}
    </ol>
  );
}

function Step({ kind, step }: { kind: string; step: RoutineStep }) {
  const { t } = useI18n();
  // "would" is the outcome of a test run, which the result above already says.
  const outcome = step.outcome && step.outcome !== 'would' ? (t.routines.outcomes[step.outcome] ?? step.outcome) : undefined;
  return (
    <li className="step" data-ok={step.ok}>
      <Icon name={step.ok ? 'check' : 'close'} />
      <span>
        <span className="visually-hidden">{step.ok ? t.routines.ok : t.routines.notOk}, </span>
        {kind}: <CoreText>{step.text}</CoreText>
        {outcome && ` (${outcome})`}
      </span>
    </li>
  );
}
