import { useEffect, useId, useRef, useState } from 'react';
import { pairingLink, type EndedPhonePairing, type NewPhonePairing, type PairingEnd, type PhonePairing } from '@pebbo/contracts';
import { useI18n } from '../i18n';
import { Icon } from '../icons';
import type { Person } from './api';
import { seenText } from './Devices';
import { focusIfLost } from '../focus';
import { ownerName } from './owner';
import { phonesApi } from './phonesApi';
import { QrCode } from './QrCode';
import { useShell } from './shell';
import { Badge, Entry, Field, Fill, FormCard, Panel, RemoveButton } from './ui';
import { useResource } from './useResource';

const REFRESH_MS = 3000;
/** As long as the core names an end (`ENDED_KNOWN_SECONDS`). */
const GONE_MS = 10 * 60_000;

const minutes = (seconds: number) => Math.max(1, Math.ceil(seconds / 60));

type End = Omit<EndedPhonePairing, 'reason'> & { reason: PairingEnd | 'gone' };

const keyOf = (end: End) => `${end.id} ${end.reason}`;

/**
 * The ends worth a message. The core names only the end of a person's newest code, and codes that
 * were replaced. Those are news only to the page that showed them, until the newer code ends too.
 */
function worthSaying(ends: End[], shownHere: number | undefined): End[] {
  const said = ends.filter((end) => end.reason !== 'replaced' || end.id === shownHere);
  return said.filter((end, index) => !said.slice(index + 1).some((later) => later.person_id === end.person_id));
}

/** Pair phones with a code and a QR code, and remove paired phones. */
export function Phones({ people }: { people: Person[] }) {
  const { t, format } = useI18n();
  const phones = useResource(phonesApi.list, REFRESH_MS);
  /** The code this page shows. The core gives it out only once. */
  const [pairing, setPairing] = useState<NewPhonePairing>();
  /** The last code shown here, also when it is over, and the name of its person at that time. */
  const [shownHere, setShownHere] = useState<{ id: number; name: string | undefined }>();
  /** The code shown here ended, and the core no longer knows why. */
  const [gone, setGone] = useState<End>();
  const [dismissed, setDismissed] = useState<string[]>([]);
  const [personId, setPersonId] = useState(people[0]?.id ?? 0);
  const { announce, holdFocus } = useShell();
  const personSelect = useRef<HTMLSelectElement>(null);
  const wasPairing = useRef(false);

  // The form is back in place of the code. The keyboard focus was on what is gone now.
  useEffect(() => {
    if (wasPairing.current && !pairing) focusIfLost(personSelect.current);
    wasPairing.current = pairing !== undefined;
  }, [pairing]);

  const { data, loadError } = phones;
  useEffect(() => {
    // Without news from the core, nothing is known about the code.
    if (!pairing || !data || loadError !== undefined || data.pairings.some((item) => item.id === pairing.id)) return;
    if (!data.ended.some((item) => item.id === pairing.id)) {
      setGone({ id: pairing.id, person_id: pairing.person_id, reason: 'gone' });
    }
    setPairing(undefined);
  }, [pairing, data, loadError]);

  useEffect(() => {
    if (!gone) return;
    const timer = setTimeout(() => setGone(undefined), GONE_MS);
    return () => clearTimeout(timer);
  }, [gone]);

  // Whatever the core knows of a newer code of this person counts more, and the number of a removed
  // person can belong to someone else.
  const goneCounts =
    gone &&
    data &&
    ![...data.pairings, ...data.ended].some((item) => item.person_id === gone.person_id) &&
    people.some((person) => person.id === gone.person_id && person.name === shownHere?.name);
  const known = data && worthSaying(goneCounts ? [...data.ended, gone] : data.ended, shownHere?.id);
  // The core names an end only for a while, so the messages go by themselves.
  const ends = (known ?? []).filter((end) => !dismissed.includes(keyOf(end)) && people.some((person) => person.id === end.person_id));
  const messages = [...new Set(ends.map((end) => end.reason))].map((reason) => {
    const same = ends.filter((end) => end.reason === reason);
    const names = same.map((end) => ownerName(people, end.person_id, t)).join(', ');
    return { reason, names, keys: same.map(keyOf), text: t.phones.codeEnded[reason](names) };
  });

  // Said when it happens. What was over before this page was opened only stands there.
  const said = useRef<Set<string>>(undefined);
  useEffect(() => {
    if (!data) return;
    const before = said.current;
    const fresh = messages.filter((message) => message.keys.some((key) => !before?.has(key)));
    said.current = new Set([...(before ?? []), ...messages.flatMap((message) => message.keys)]);
    if (before && fresh.length > 0) announce(fresh.map((message) => message.text).join(' '));
  });

  function endCode({ id, person_id }: PhonePairing) {
    // Whoever ends a code here hears it once and needs no message about it.
    setDismissed((before) => [...before, keyOf({ id, person_id, reason: 'cancelled' })]);
    return phones.run(() => phonesApi.cancelPairing(id), t.phones.codeEnded.cancelled(ownerName(people, person_id, t)));
  }

  function dismiss(keys: string[]) {
    const settleFocus = holdFocus();
    setDismissed((before) => [...before, ...keys]);
    settleFocus();
  }

  async function createCode() {
    let created: NewPhonePairing | undefined;
    const worked = await phones.run(async () => {
      created = await phonesApi.createPairing(personId);
    });
    // Shown only now that the list of open pairings knows it. Before, it would count as over.
    if (created) {
      setPairing(created);
      setShownHere({ id: created.id, name: people.find((person) => person.id === personId)?.name });
      setGone(undefined);
    }
    return worked;
  }

  return (
    <section className="group" aria-label={t.phones.title}>
      <h2>{t.phones.title}</h2>
      <Panel area={t.phones.title} resource={phones}>
        {(data) => (
          <>
            {data.phones.length === 0 ? (
              <p className="group-empty">{t.phones.empty}</p>
            ) : (
              <ul className="entries" aria-label={t.phones.list}>
                {data.phones.map((phone) => (
                  <Entry
                    key={phone.id}
                    title={phone.name}
                    badge={<Badge>{ownerName(people, phone.person_id, t)}</Badge>}
                    actions={
                      <RemoveButton
                        label={t.phones.unpair}
                        item={phone.name}
                        question={t.phones.unpairQuestion(phone.name)}
                        onRemove={() => phones.run(() => phonesApi.remove(phone.id), t.phones.unpaired(phone.name))}
                      />
                    }
                  >
                    <p className="entry-meta">
                      {phone.last_seen_at === null ? t.phones.unconfirmed : seenText(phone.last_seen_at, t.phones, t, format)}
                    </p>
                  </Entry>
                ))}
              </ul>
            )}
            <OpenCodes
              codes={data.pairings.filter((item) => item.id !== pairing?.id)}
              people={people}
              onEnd={endCode}
            />
            {messages.map(({ reason, names, keys, text }) => (
              <div key={reason} className="message message-notice">
                <Icon name="alert" />
                <p>{text}</p>
                <button
                  type="button"
                  className="icon-button"
                  aria-label={t.common.actionOn(t.common.dismiss, `${t.phones.endMessage}, ${names}`)}
                  onClick={() => dismiss(keys)}
                >
                  <Icon name="close" />
                </button>
              </div>
            ))}
            {pairing ? (
              <OpenPairing
                key={pairing.id}
                pairing={pairing}
                person={ownerName(people, pairing.person_id, t)}
                secondsLeft={
                  loadError === undefined ? data.pairings.find((item) => item.id === pairing.id)?.seconds_left : undefined
                }
                // The code stays on the screen until the core has ended it.
                onCancel={() => void endCode(pairing)}
              />
            ) : (
              <FormCard
                title={t.phones.pairFor}
                submit={t.phones.createCode}
                ready={personId !== 0}
                onSubmit={createCode}
                note={<p className="hint">{t.phones.hint}</p>}
              >
                <Field label={t.common.owner} grow>
                  <select ref={personSelect} value={personId} onChange={(event) => setPersonId(Number(event.target.value))}>
                    {people.map((person) => (
                      <option key={person.id} value={person.id}>
                        {person.name}
                      </option>
                    ))}
                  </select>
                </Field>
              </FormCard>
            )}
          </>
        )}
      </Panel>
    </section>
  );
}

interface OpenCodesProps {
  codes: PhonePairing[];
  people: Person[];
  onEnd(code: PhonePairing): Promise<boolean>;
}

/** Codes that are still valid but not shown here, for example after the page was loaded again. */
function OpenCodes({ codes, people, onEnd }: OpenCodesProps) {
  const { t } = useI18n();
  if (codes.length === 0) return null;
  return (
    <ul className="entries" aria-label={t.phones.openCodes}>
      {codes.map((code) => {
        const person = ownerName(people, code.person_id, t);
        return (
          <Entry
            key={code.id}
            title={t.phones.codeFor(person)}
            actions={
              <RemoveButton
                label={t.phones.endCode}
                item={person}
                question={t.phones.endCodeQuestion(person)}
                onRemove={() => onEnd(code)}
              />
            }
          >
            <p className="entry-meta">
              {t.phones.validFor(minutes(code.seconds_left))} {t.phones.openHint}
            </p>
          </Entry>
        );
      })}
    </ul>
  );
}

interface OpenPairingProps {
  pairing: NewPhonePairing;
  person: string;
  /** What the core said last. Missing while the core does not answer. */
  secondsLeft: number | undefined;
  onCancel(): void;
}

function OpenPairing({ pairing, person, secondsLeft, onCancel }: OpenPairingProps) {
  const { t } = useI18n();
  const [address, setAddress] = useState(pairing.addresses[0] ?? '');
  const card = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const codeId = useId();

  // Took the place of the form, whose button had the focus.
  useEffect(() => focusIfLost(card.current), []);

  return (
    <div ref={card} className="card pairing" role="group" aria-labelledby={titleId} aria-describedby={codeId} tabIndex={-1}>
      {address ? (
        <QrCode value={pairingLink({ address, code: pairing.code, ...(pairing.identity !== null && { identity: pairing.identity }) })} label={t.phones.qr(person)} />
      ) : (
        <p className="group-empty">{t.phones.noAddress}</p>
      )}
      <div className="pairing-info">
        <h2 id={titleId}>{t.phones.codeFor(person)}</h2>
        <p>
          <Fill text={t.phones.instructions} values={{ name: <strong>{person}</strong> }} />
        </p>
        <p id={codeId} className="code" role="group" aria-label={t.phones.code}>
          {pairing.code.slice(0, 3)} {pairing.code.slice(3)}
        </p>
        {pairing.addresses.length > 1 ? (
          <Field label={t.phones.address}>
            <select value={address} onChange={(event) => setAddress(event.target.value)}>
              {pairing.addresses.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </select>
          </Field>
        ) : (
          <p className="entry-meta">{t.phones.addressLine(address || t.phones.unknownAddress)}</p>
        )}
        {!pairing.reachable && (
          <p className="message message-notice" role="note">
            {t.phones.notReachable}
          </p>
        )}
        <p className="entry-meta">{secondsLeft === undefined ? t.phones.validUnknown : t.phones.validFor(minutes(secondsLeft))}</p>
        <div className="actions">
          <button type="button" className="button" onClick={onCancel}>
            {t.common.cancel}
          </button>
        </div>
      </div>
    </div>
  );
}
