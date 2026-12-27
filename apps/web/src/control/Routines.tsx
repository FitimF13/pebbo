import type { AppApproval } from '@pebbo/contracts';
import { useContext, useState } from 'react';
import { useI18n, type Language, type Messages } from '../i18n';
import { Icon } from '../icons';
import { addressOf } from '../route';
import { SpokenLanguage } from '../spoken';
import { CoreError, type Person } from './api';
import { isOpen } from './approvalsApi';
import { useSettling } from './decisions';
import { ownerName } from './owner';
import { daysOf, routinesApi, WEEK, type Routine, type RoutineChange, type RoutinePreview, type RoutineRun, type RoutineStep } from './routinesApi';
import { ActionButton, Badge, CoreMessage, CoreText, Entry, FaceNote, Field, FormCard, Panel, RemoveButton, type Tone } from './ui';
import { useResource, type Run } from './useResource';

const REFRESH_MS = 4000;
const SHOWN_RUNS = 10;
const MOST_MINUTES = 7 * 24 * 60;

const readRoutines = async () => {
  const [routines, runs] = await Promise.all([routinesApi.routines(), routinesApi.runs()]);
  return { routines, runs };
};

function statusOf(routine: Routine, t: Messages): { text: string; tone: Tone } {
  if (routine.status === 'active' && routine.blocked?.length) return { text: t.routines.status.blocked, tone: 'notice' };
  if (routine.status === 'active') return { text: t.routines.status.active, tone: 'good' };
  if (routine.status === 'paused') return { text: t.routines.status.paused, tone: 'plain' };
  return routine.waiting_for_owner
    ? { text: t.routines.status.waiting, tone: 'notice' }
    : { text: t.routines.status.draft, tone: 'plain' };
}

/**
 * The language of what the core says about a routine now. A device step without English words is an
 * older one or in the language model's words, so an English core can read it back in two languages.
 */
function writtenIn(spoken: Language | undefined, { actions }: Routine): Language | undefined {
  return spoken === 'en' && actions.some((step) => step.type === 'tool' && !step.spoken_en) ? undefined : spoken;
}

/**
 * Routines taught by talking to Pebbo: change, pause, resume, approve, try, delete and the run log.
 * Without `approvals` nobody knows whether a held step still waits for a decision.
 */
export function Routines({ people, approvals }: { people: Person[]; approvals?: AppApproval[] | undefined }) {
  const { language, t } = useI18n();
  const spoken = useContext(SpokenLanguage);
  const resource = useResource(readRoutines, REFRESH_MS);
  return (
    <Panel area={t.control.sections.routines.label} resource={resource}>
      {({ routines, runs }) => (
        <>
          {spoken && spoken !== language && routines.length > 0 && <p className="hint">{t.routines.otherLanguage}</p>}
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
                  approvals={approvals}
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

interface RoutineProps {
  routine: Routine;
  owner: string;
  runs: RoutineRun[];
  run: Run;
  approvals: AppApproval[] | undefined;
}

function RoutineEntry({ routine, owner, runs, run, approvals }: RoutineProps) {
  const { t, format } = useI18n();
  const written = writtenIn(useContext(SpokenLanguage), routine);
  const [open, setOpen] = useState(false);
  // With the language of the moment: the core can restart in another one while the answer stays.
  const [answer, setAnswer] = useState<{ text: string; written: Language | undefined }>();
  // The version the form was opened with, not what a refresh brings.
  const [editing, setEditing] = useState<Routine>();
  const status = statusOf(routine, t);
  const active = routine.status === 'active';
  const again = !active && !!routine.approval_missing;
  // A press approves only what the page showed when it began. So the button is a new element
  // whenever it starts to approve or stands for another version, and does nothing for a moment.
  const version = again || routine.waiting_for_owner ? routine.version : undefined;
  const [approval, setApproval] = useState({ version, round: 0 });
  if (approval.version !== version) setApproval({ version, round: approval.round + (version === undefined ? 0 : 1) });
  const settling = useSettling([approval.round]);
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
          {routine.waiting_for_owner && !routine.needs_review && (
            <ActionButton
              key={`approve-${approval.round}`}
              kind="primary"
              disabled={settling}
              label={t.routines.approve}
              item={routine.name}
              onClick={() => void run(() => routinesApi.setStatus(routine, 'active'), t.routines.approved(routine.name))}
            />
          )}
          {/* One button for pausing and resuming, so the keyboard focus survives the change. */}
          {(active || (routine.status === 'paused' && !routine.needs_review)) && (
            <ActionButton
              key={`switch-${approval.round}`}
              disabled={again && settling}
              label={active ? t.routines.pause : again ? t.routines.approveAgain : t.routines.resume}
              item={routine.name}
              onClick={() =>
                void run(
                  () => (again ? routinesApi.approveAgain(routine) : routinesApi.setStatus(routine, active ? 'paused' : 'active')),
                  (active ? t.routines.paused : again ? t.routines.approved : t.routines.resumed)(routine.name),
                )
              }
            />
          )}
          {(routine.status !== 'draft' || routine.waiting_for_owner) && (
            <ActionButton
              label={editing ? t.common.cancel : t.routines.edit}
              item={routine.name}
              expanded={editing !== undefined}
              onClick={() => setEditing(editing ? undefined : routine)}
            />
          )}
          <ActionButton
            label={t.routines.test}
            item={routine.name}
            onClick={() => void run(async () => setAnswer({ text: (await routinesApi.test(routine.id)).say, written }), t.routines.tested)}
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
        <CoreText written={written}>{routine.description}</CoreText>
      </p>
      <p className="entry-meta">{details.join(' · ')}</p>
      {editing && (
        <RoutineForm
          key={editing.version}
          routine={editing}
          outdated={editing.version !== routine.version}
          onReload={() => setEditing(routine)}
          onSave={(change) =>
            run(
              async () => {
                const changed = await routinesApi.edit(editing, change);
                setEditing(undefined);
                return changed;
              },
              ({ waiting_for_owner }) => (waiting_for_owner ? t.routines.changedWaiting : t.routines.changed)(routine.name),
            )
          }
        />
      )}
      {!!routine.blocked?.length && <p className="answer">{t.routines.blocked(routine.blocked.join(', '))}</p>}
      {again && !routine.needs_review && <p className="answer">{t.routines.approvalMissing}</p>}
      {routine.review_unavailable && <p className="answer">{t.routines.reviewUnavailable}</p>}
      {routine.needs_review && <DeviceReview key={routine.version} routine={routine} run={run} />}
      {answer && (
        <p className="answer">
          <CoreText written={answer.written}>{answer.text}</CoreText>
        </p>
      )}
      {open && runs.some((entry) => entry.actions.some((step) => step.outcome === 'held')) && <HeldStep routine={routine} approvals={approvals} />}
      {open && <RunLog runs={runs} />}
    </Entry>
  );
}

interface RoutineFormProps {
  routine: Routine;
  /** The routine was changed elsewhere after the form was opened. */
  outdated: boolean;
  onReload(): void;
  onSave(change: RoutineChange): Promise<boolean>;
}

/** Changes what needs no new check of devices. Everything else is taught again. */
function RoutineForm({ routine, outdated, onReload, onSave }: RoutineFormProps) {
  const { t, format } = useI18n();
  const shownDays = daysOf(routine);
  const [name, setName] = useState(routine.name);
  const [at, setAt] = useState(routine.trigger.at ?? '');
  const [days, setDays] = useState(shownDays ?? []);
  const [gap, setGap] = useState(`${routine.cooldown_minutes}`);
  const [texts, setTexts] = useState(routine.actions.map(({ text }) => text ?? ''));
  const timed = routine.trigger.type === 'time';
  const spoken = routine.actions.flatMap(({ type }, step) => (type === 'say' || type === 'remind' ? [step] : []));
  const newTexts = spoken.filter((step) => texts[step] !== routine.actions[step]!.text);

  const change: RoutineChange = {
    ...(name !== routine.name && { name: name.trim() }),
    ...(timed && at !== routine.trigger.at && { at }),
    ...(shownDays && `${days}` !== `${shownDays}` && { weekdays: days }),
    ...(Number(gap) !== routine.cooldown_minutes && { cooldown_minutes: Number(gap) }),
    ...(newTexts.length > 0 && { texts: newTexts.map((step) => ({ step, text: texts[step]!.trim() })) }),
  };
  const complete =
    name.trim() !== '' &&
    (!timed || at !== '') &&
    (!shownDays || days.length > 0) &&
    /^\d+$/.test(gap) &&
    Number(gap) <= MOST_MINUTES &&
    spoken.every((step) => texts[step]!.trim() !== '');

  return (
    <FormCard
      title={t.routines.editTitle}
      submit={t.common.save}
      ready={!outdated && complete && Object.keys(change).length > 0}
      onSubmit={() => onSave(change)}
      note={
        <>
          <div role="status">{outdated && <p className="answer">{t.routines.changedMeanwhile}</p>}</div>
          {outdated && <ActionButton label={t.routines.loadCurrent} item={routine.name} onClick={onReload} />}
          <p className="hint">
            {t.routines.editHint} {routine.needs_owner && t.routines.editNeedsApproval}
          </p>
        </>
      }
    >
      <Field label={t.common.name} grow>
        <input value={name} onChange={(event) => setName(event.target.value)} maxLength={200} autoFocus />
      </Field>
      {timed && (
        <Field label={t.routines.time}>
          <input type="time" value={at} onChange={(event) => setAt(event.target.value)} />
        </Field>
      )}
      <Field label={t.routines.gap}>
        <input type="number" value={gap} onChange={(event) => setGap(event.target.value)} min={0} max={MOST_MINUTES} step={1} />
      </Field>
      {shownDays && (
        <fieldset className="days">
          <legend>{t.routines.days}</legend>
          {WEEK.map((day) => (
            <label key={day}>
              <input
                type="checkbox"
                checked={days.includes(day)}
                onChange={(event) => setDays(WEEK.filter((other) => (other === day ? event.target.checked : days.includes(other))))}
              />
              {format.weekdays([day])}
            </label>
          ))}
        </fieldset>
      )}
      {spoken.map((step) => (
        <Field key={step} label={t.routines.stepText} {...(spoken.length > 1 && { hint: t.routines.step(step + 1) })} grow>
          <input value={texts[step]} onChange={(event) => setTexts(texts.with(step, event.target.value))} maxLength={500} />
        </Field>
      ))}
    </FormCard>
  );
}

/** A new version unmounts the whole decision, including a preview still on its way. */
function DeviceReview({ routine, run }: Pick<RoutineProps, 'routine' | 'run'>) {
  const { t } = useI18n();
  const written = writtenIn(useContext(SpokenLanguage), routine);
  const [review, setReview] = useState<RoutinePreview & { written: Language | undefined }>();
  const [busy, setBusy] = useState(false);
  const token = review?.preview;
  const settling = useSettling([token]);

  async function read() {
    setReview({ ...(await routinesApi.preview(routine)), written });
  }

  async function decide(preview?: string) {
    setBusy(true);
    setReview(undefined);
    await run(async () => {
      if (!preview) return read();
      try {
        await routinesApi.setStatus(routine, 'active', preview);
      } catch (error) {
        // Show the changed devices. Never carry the yes over to the new preview.
        if (error instanceof CoreError && error.status === 409) await read();
        throw error;
      }
    }, preview ? t.routines.approved(routine.name) : undefined);
    setBusy(false);
  }

  return (
    <>
      <p className="answer">{t.routines.reviewNeeded}</p>
      <ActionButton label={t.routines.review} item={routine.name} disabled={busy} onClick={() => void decide()} />
      {review && !token && <p className="answer">{t.routines.recreate}</p>}
      {review && review.steps.length > 0 && (
        <>
          <p>{t.routines.currentSteps}</p>
          <ol className="run-log">
            {review.steps.map(({ text, tool, targets, blocked, unchecked_selectors, asks_each_time }, index) => (
              <li key={index}>
                {blocked && <strong>{t.routines.blockedStep} </strong>}
                <CoreText written={review.written}>{text}</CoreText>
                {asks_each_time && <p>{t.routines.asksEachTime}</p>}
                {unchecked_selectors?.length ? <p>{t.routines.uncheckedSelectors(unchecked_selectors.join(', '))}</p> : null}
                {tool && <p className="entry-meta">{tool}</p>}
                {targets.map(({ name, area, domain, kind }, i) => (
                  <p key={i}>{[name, area, domain, kind].filter(Boolean).join(' · ')}</p>
                ))}
              </li>
            ))}
          </ol>
          {token && (
            <ActionButton
              kind="primary"
              label={t.routines.approveReview}
              item={routine.name}
              disabled={busy || settling}
              onClick={() => void decide(token)}
            />
          )}
        </>
      )}
    </>
  );
}

/**
 * What is known about the requests of a routine with held steps. The core stores neither which
 * request belongs to a step nor in the run what came of it, so this claims neither.
 */
function HeldStep({ routine, approvals }: { routine: Routine; approvals: AppApproval[] | undefined }) {
  const { t } = useI18n();
  const now = Date.now() / 1000;
  // An older request belongs to a deleted routine that had the same number.
  const requests = approvals?.filter((request) => request.origin === `routine:${routine.id}` && request.created_at >= routine.created_at);
  const waiting = requests?.filter((request) => isOpen(request, now)) ?? [];
  // The core reports a request that a restart ended as failed, but nobody may ever have said yes to it.
  const restarted = (request: AppApproval) => request.status === 'failed' && request.outcome === 'restart';
  const ran = (...states: AppApproval['status'][]) => requests?.some((request) => states.includes(request.status) && !restarted(request));
  const known = [
    ...(waiting.some((request) => request.can_approve) ? [t.routines.heldOpen] : waiting.length > 0 ? [t.routines.heldOther] : []),
    ...(ran('executing') ? [t.routines.heldRunning] : []),
    ...(ran('done', 'failed') ? [t.routines.heldApproved] : []),
    ...(requests?.some(restarted) ? [t.routines.heldRestart] : []),
  ];
  const text = !requests ? t.routines.heldUnknown : known.length > 0 ? known.join(' ') : t.routines.heldClosed;
  return (
    <p className="answer">
      {t.routines.held} {text} <a href={addressOf('approvals')}>{t.routines.toApprovals}</a>
    </p>
  );
}

/**
 * The log stays in the language it was written in, and the core does not store which one that was.
 * German is the default. An English core may have spoken German before, so nothing is claimed there.
 */
function useLogLanguage(): Language | undefined {
  return useContext(SpokenLanguage) === 'de' ? 'de' : undefined;
}

function RunLog({ runs }: { runs: RoutineRun[] }) {
  const { t, format } = useI18n();
  const written = useLogLanguage();
  if (runs.length === 0) return <p className="entry-meta">{t.routines.neverRan}</p>;
  return (
    <ol className="run-log" aria-label={t.routines.log}>
      {runs.map((run) => (
        <li key={run.id}>
          <p>
            <strong>{t.routines.results[run.result]}</strong> · {format.dateTime(run.started_at)} · <CoreText written={written}>{run.trigger}</CoreText>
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
  const written = useLogLanguage();
  // "would" is the outcome of a test run, which the result above already says.
  const outcome = step.outcome && step.outcome !== 'would' ? (t.routines.outcomes[step.outcome] ?? step.outcome) : undefined;
  // Nobody knows yet what becomes of words that are still being said.
  const open = step.outcome === 'saying';
  return (
    <li className="step" data-ok={open ? undefined : step.ok}>
      <Icon name={open ? 'routines' : step.ok ? 'check' : 'close'} />
      <span>
        {!open && <span className="visually-hidden">{step.ok ? t.routines.ok : t.routines.notOk}, </span>}
        {kind}: {step.ok || open ? <CoreText written={written}>{step.text}</CoreText> : <CoreMessage text={step.text} written={written} />}
        {outcome && ` (${outcome})`}
      </span>
    </li>
  );
}
