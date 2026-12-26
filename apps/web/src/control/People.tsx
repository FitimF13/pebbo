import { useState } from 'react';
import { VOICE_TERMS } from '@pebbo/contracts';
import { useI18n, type Messages } from '../i18n';
import type { Format } from '../i18n/format';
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

const sameName = (one: string, other: string) => one.trim().toLowerCase() === other.trim().toLowerCase();

function Claim({ claim, people, run, decisions: { locked, decide } }: ClaimProps) {
  const { t } = useI18n();
  const match = people.find((person) => person.id === claim.person_id);
  // Nobody is suggested: a voice belongs to someone only once a person says so.
  const [chosen, setChosen] = useState<number>();
  const person = match ?? people.find((candidate) => candidate.id === chosen);
  const allowed = person !== undefined && claim.candidates.includes(person.id);
  const candidates = people.filter((candidate) => claim.candidates.includes(candidate.id));
  const hintId = `claim-hint-${claim.id}`;
  let hint = claim.agreed || !person ? t.claims.onlyIfSure : t.claims.agreedBefore(person.name);
  if (claim.outdated) hint = t.claims.outdated;
  else if (match && !allowed) hint = match.role === 'child' ? t.claims.child : t.claims.notAgreed(match.name);
  else if (!match && candidates.length === 0) hint = t.claims.inviteFirst;
  // Pebbo may have misheard the name, or someone else with a similar one spoke.
  const differs = allowed && !claim.outdated && !sameName(claim.claimed_name, person.name);

  return (
    <div className="request">
      <p>
        <Fill text={t.claims.introduced} values={{ name: <strong>{claim.claimed_name}</strong> }} />
        {!match && !claim.outdated && ` ${t.claims.notInvited}`}
      </p>
      <p id={hintId} className="hint">
        {differs && (
          <>
            <strong>{t.claims.differs(claim.claimed_name, person.name)}</strong>{' '}
          </>
        )}
        {hint}
      </p>
      <div className="actions">
        {!match && !claim.outdated && candidates.length > 0 && (
          <select
            aria-label={t.claims.choose}
            aria-describedby={hintId}
            value={chosen ?? ''}
            onChange={(event) => setChosen(event.target.value === '' ? undefined : Number(event.target.value))}
          >
            <option value="">{t.claims.choose}</option>
            {candidates.map((candidate) => (
              <option key={candidate.id} value={candidate.id}>
                {candidate.name}
              </option>
            ))}
          </select>
        )}
        {!claim.outdated && (match ? allowed : candidates.length > 0) && (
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

/** Whether the person's own consent stands, recognised right now or paused. */
const agreed = ({ voice_status: status }: Person) => status === 'on' || status === 'paused';

function voiceStatus(person: Person, t: Messages, format: Format): string {
  const texts = t.people;
  const own = person.role === 'owner';
  switch (person.voice_status) {
    case 'on': {
      const known = person.voice_samples === 0 ? texts.voiceUnknown : texts.voiceKnown(person.voice_samples);
      const { voice_agreed_at: at, voice_agreed_via: via } = person;
      return at === null || via === null ? known : `${known} · ${texts.agreed(format.dateTime(at), texts.ways[via])}`;
    }
    case 'paused':
      return own ? texts.voicePaused : `${texts.voicePaused}. ${texts.resumesAlone}`;
    case 'ask':
      if (person.role === 'child') return texts.askChild;
      return own ? texts.askOwner : `${texts.ask} ${texts.agreesAlone}`;
    case 'off':
      if (person.role === 'child') return `${texts.voiceOff}. ${texts.noChildren}`;
      return own ? texts.voiceOff : `${texts.voiceOff}. ${texts.agreesAlone}`;
  }
}

export function People({ people, claims, run }: { people: Person[]; claims: VoiceClaim[]; run: Run }) {
  const { t, format } = useI18n();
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
    // Only the owner gets here, for their own voice. The core refuses it for anyone else.
    if (enabled && !(await confirm({ text: t.people.agreeQuestion, action: t.people.agree }))) return;
    await run(
      () => controlApi.updatePerson(person.id, enabled ? { voice_enabled: true, agreed_to: VOICE_TERMS } : { voice_enabled: false }),
      enabled ? t.people.recogniseOn(person.name) : t.people.recogniseOff(person.name),
    );
  }

  async function pause(person: Person, paused: boolean) {
    // Like switching it off, this ends the requests of voices without a profile (decision 183).
    if (paused && endsRequests && !(await confirm({ text: question(t.people.pauseQuestion), action: t.people.pause }))) return;
    await run(
      () => controlApi.updatePerson(person.id, { voice_paused: paused }),
      paused ? t.people.pausedNow : t.people.resumedNow,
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
                {/* Nobody agrees for someone else, so for others the switch only turns off. */}
                {(person.role === 'owner' || agreed(person)) && (
                  <Switch
                    label={t.people.recognise}
                    item={person.name}
                    checked={agreed(person)}
                    onChange={(enabled) => void recognise(person, enabled)}
                  />
                )}
                {person.role === 'owner' && agreed(person) && (
                  <button
                    type="button"
                    className="button"
                    onClick={() => void pause(person, person.voice_status === 'on')}
                  >
                    {person.voice_status === 'on' ? t.people.pause : t.people.resume}
                  </button>
                )}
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
            <p className="entry-meta">{voiceStatus(person, t, format)}</p>
          </Entry>
        ))}
      </ul>
      <FormCard
        title={t.people.addTitle}
        submit={t.people.invite}
        ready={name.trim() !== ''}
        onSubmit={() => run(() => controlApi.addPerson(name.trim(), role), t.people.invited(name.trim()))}
        onDone={() => setName('')}
        note={
          <>
            <p className="hint">{t.people.hint}</p>
            {/* What Pebbo does not say aloud, because it would tell a stranger who lives here (decision 183). */}
            <p className="hint">{t.people.noRequest}</p>
          </>
        }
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
