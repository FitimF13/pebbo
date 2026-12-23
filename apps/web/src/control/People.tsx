import { useState } from 'react';
import { useI18n, type Messages } from '../i18n';
import { controlApi, type Person, type Role, type VoiceClaim } from './api';
import { Badge, Entry, Field, Fill, FormCard, Pebble, RemoveButton, Switch } from './ui';
import type { Resource } from './useResource';

type Run = Resource<unknown>['run'];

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
  if (claims.length === 0) return null;
  return (
    <section className="requests" aria-label={t.claims.label}>
      {claims.map((claim) => (
        <Claim key={claim.id} claim={claim} people={people} run={run} />
      ))}
    </section>
  );
}

function Claim({ claim, people, run }: { claim: VoiceClaim; people: Person[]; run: Run }) {
  const { t } = useI18n();
  const match = people.find((person) => person.id === claim.person_id);
  const [chosen, setChosen] = useState(people[0]?.id ?? 0);
  const person = match ?? people.find((candidate) => candidate.id === chosen);

  return (
    <div className="request">
      <p>
        <Fill text={t.claims.introduced} values={{ name: <strong>{claim.claimed_name}</strong> }} />
        {!match && ` ${t.claims.notInvited}`}
      </p>
      <div className="actions">
        {!match && (
          <select aria-label={t.claims.choose} value={chosen} onChange={(event) => setChosen(Number(event.target.value))}>
            {people.map((candidate) => (
              <option key={candidate.id} value={candidate.id}>
                {candidate.name}
              </option>
            ))}
          </select>
        )}
        {person && (
          <button
            type="button"
            className="button button-primary"
            onClick={() => void run(() => controlApi.confirmClaim(claim.id, person.id), t.claims.confirmed(person.name))}
          >
            {match ? t.claims.confirm(match.name) : t.claims.assign}
          </button>
        )}
        <button type="button" className="button" onClick={() => void run(() => controlApi.rejectClaim(claim.id), t.claims.rejected)}>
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

export function People({ people, run }: { people: Person[]; run: Run }) {
  const { t } = useI18n();
  const [name, setName] = useState('');
  const [role, setRole] = useState<Role>('adult');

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
                  onChange={(enabled) =>
                    void run(
                      () => controlApi.updatePerson(person.id, { voice_enabled: enabled }),
                      enabled ? t.people.recogniseOn(person.name) : t.people.recogniseOff(person.name),
                    )
                  }
                />
                {person.voice_samples > 0 && (
                  <RemoveButton
                    label={t.people.forgetVoice}
                    item={person.name}
                    question={t.people.forgetQuestion(person.name)}
                    onRemove={() => run(() => controlApi.resetVoice(person.id), t.people.forgotten(person.name))}
                  />
                )}
                {person.role !== 'owner' && (
                  <RemoveButton
                    label={t.common.remove}
                    item={person.name}
                    question={t.people.removeQuestion(person.name)}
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
