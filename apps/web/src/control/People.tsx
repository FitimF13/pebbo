import { useState } from 'react';
import { useI18n, type Messages } from '../i18n';
import { controlApi, type Person, type Role, type VoiceClaim } from './api';
import { useDecisions, type Decisions } from './decisions';
import { useShell } from './shell';
import { Badge, Entry, Field, Fill, FormCard, Pebble, RemoveButton, Switch } from './ui';
import type { Run } from './useResource';

export function OwnerSetup({ run }: { run: Run }) {
  const { t } = useI18n();
  const [name, setName] = useState('');
  return (
    <FormCard
      title={t.setup.title}
      submit={t.setup.submit}
      ready={name.trim() !== ''}
      onSubmit={() => run(() => controlApi.addPerson(name.trim(), 'owner'))}
      note={<p className="hint">{t.setup.text}</p>}
    >
      <Field label={t.setup.name} grow>
        <input value={name} onChange={(event) => setName(event.target.value)} maxLength={60} autoComplete="given-name" />
      </Field>
    </FormCard>
  );
}

/** Voices that introduced themselves and wait for a confirmation. Shown above every section. */
export function VoiceClaims({ claims, people, run }: { claims: VoiceClaim[]; people: Person[]; run: Run }) {
  const { t } = useI18n();
  const decisions = useDecisions(claims.map((claim) => claim.id));
  if (claims.length === 0) return null;
  return (
    <section className="requests" aria-label={t.claims.label}>
      {claims.map((claim) => (
        <Claim key={claim.id} claim={claim} people={people} run={run} decisions={decisions} />
      ))}
    </section>
  );
}

interface ClaimProps {
  claim: VoiceClaim;
  people: Person[];
  run: Run;
  decisions: Decisions;
}

function Claim({ claim, people, run, decisions: { locked, decide } }: ClaimProps) {
  const { t } = useI18n();
  const match = people.find((person) => person.id === claim.person_id);
  // Nobody is suggested: a voice belongs to someone only once a person says so.
  const [chosen, setChosen] = useState<number>();
  const person = match ?? people.find((candidate) => candidate.id === chosen);
  const allowed = person?.voice_enabled ?? false;
  const hintId = `claim-hint-${claim.id}`;
  let hint = t.claims.onlyIfSure;
  if (claim.outdated) hint = t.claims.outdated;
  else if (match && !allowed) hint = t.claims.voiceOff(match.name);

  return (
    <div className="request">
      <p>
        <Fill text={t.claims.introduced} values={{ name: <strong>{claim.claimed_name}</strong> }} />
        {!match && !claim.outdated && ` ${t.claims.notInvited}`}
      </p>
      <p id={hintId} className="hint">
        {hint}
      </p>
      <div className="actions">
        {!match && !claim.outdated && (
          <select
            aria-label={t.claims.choose}
            aria-describedby={hintId}
            value={chosen ?? ''}
            onChange={(event) => setChosen(event.target.value === '' ? undefined : Number(event.target.value))}
          >
            <option value="">{t.claims.choose}</option>
            {people
              .filter((candidate) => candidate.voice_enabled)
              .map((candidate) => (
                <option key={candidate.id} value={candidate.id}>
                  {candidate.name}
                </option>
              ))}
          </select>
        )}
        {!claim.outdated && (!match || allowed) && (
          <button
            type="button"
            className="button button-primary"
            disabled={!allowed}
            aria-disabled={locked}
            aria-describedby={hintId}
            onClick={() => person && decide(() => run(() => controlApi.confirmClaim(claim.id, person.id), t.claims.confirmed(person.name)))}
          >
            {match ? t.claims.confirm(match.name) : t.claims.assign}
          </button>
        )}
        <button
          type="button"
          className="button"
          aria-disabled={locked}
          aria-describedby={claim.outdated ? hintId : undefined}
          onClick={() => decide(() => run(() => controlApi.rejectClaim(claim.id), t.claims.rejected))}
        >
          {t.claims.reject}
        </button>
      </div>
    </div>
  );
}

function voiceStatus(person: Person, t: Messages): string {
  if (!person.voice_enabled) return t.people.voiceOff;
  return person.voice_samples === 0 ? t.people.voiceUnknown : t.people.voiceKnown(person.voice_samples);
}

export function People({ people, claims, run }: { people: Person[]; claims: VoiceClaim[]; run: Run }) {
  const { t } = useI18n();
  const { confirm } = useShell();
  const [name, setName] = useState('');
  const [role, setRole] = useState<Role>('adult');
  // Taking back anyone's voice also ends the requests that name nobody (decision 129).
  const endsRequests = claims.some((claim) => claim.person_id === null && !claim.outdated);
  const question = (...sentences: string[]) => [...sentences, ...(endsRequests ? [t.people.endsRequests] : [])].join(' ');

  async function recognise(person: Person, enabled: boolean) {
    // Turning it off deletes the stored voice in the core, so it asks like every other deletion.
    const deletes = person.voice_samples > 0 ? [t.people.deletesVoice] : [];
    if (!enabled && (deletes.length > 0 || endsRequests)) {
      const text = question(t.people.recogniseOffQuestion(person.name), ...deletes);
      const sure = await confirm({ text, action: t.people.turnOff });
      if (!sure) return;
    }
    await run(
      () => controlApi.updatePerson(person.id, { voice_enabled: enabled }),
      enabled ? t.people.recogniseOn(person.name) : t.people.recogniseOff(person.name),
    );
  }

  return (
    <>
      <ul className="entries" aria-label={t.people.list}>
        {people.map((person) => (
          <Entry
            key={person.id}
            mark={<Pebble name={person.name} id={person.id} />}
            title={person.name}
            badge={<Badge tone={person.role === 'owner' ? 'notice' : 'plain'}>{t.people.roles[person.role]}</Badge>}
            actions={
              <>
                <Switch
                  label={t.people.recognise}
                  item={person.name}
                  checked={person.voice_enabled}
                  onChange={(enabled) => void recognise(person, enabled)}
                />
                {person.voice_samples > 0 && (
                  <RemoveButton
                    label={t.people.forgetVoice}
                    item={person.name}
                    question={question(t.people.forgetQuestion(person.name))}
                    onRemove={() => run(() => controlApi.resetVoice(person.id), t.people.forgotten(person.name))}
                  />
                )}
                {person.role !== 'owner' && (
                  <RemoveButton
                    label={t.common.remove}
                    item={person.name}
                    question={question(t.people.removeQuestion(person.name))}
                    onRemove={() => run(() => controlApi.removePerson(person.id), t.people.removed(person.name))}
                  />
                )}
              </>
            }
          >
            <p className="entry-meta">{voiceStatus(person, t)}</p>
          </Entry>
        ))}
      </ul>
      <FormCard
        title={t.people.addTitle}
        submit={t.people.invite}
        ready={name.trim() !== ''}
        onSubmit={() => run(() => controlApi.addPerson(name.trim(), role), t.people.invited(name.trim()))}
        onDone={() => setName('')}
        note={<p className="hint">{t.people.hint}</p>}
      >
        <Field label={t.people.firstName} grow>
          <input value={name} onChange={(event) => setName(event.target.value)} maxLength={60} autoComplete="off" />
        </Field>
        <Field label={t.people.role}>
          <select value={role} onChange={(event) => setRole(event.target.value as Role)}>
            {(['adult', 'child', 'colleague'] as const).map((option) => (
              <option key={option} value={option}>
                {t.people.roles[option]}
              </option>
            ))}
          </select>
        </Field>
      </FormCard>
    </>
  );
}
