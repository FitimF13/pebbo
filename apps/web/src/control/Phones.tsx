import { useEffect, useId, useRef, useState } from 'react';
import { pairingLink, type NewPhonePairing, type PairingEnd, type PhonePairing } from '@pebbo/contracts';
import { useI18n } from '../i18n';
import type { Person } from './api';
import { seenText } from './Devices';
import { focusIfLost } from '../focus';
import { ownerName } from './owner';
import { phonesApi } from './phonesApi';
import { QrCode } from './QrCode';
import { useShell } from './shell';
import { ActionButton, Badge, Entry, Field, Fill, FormCard, Panel, RemoveButton } from './ui';
import { useResource } from './useResource';

const REFRESH_MS = 3000;

const minutes = (seconds: number) => Math.max(1, Math.ceil(seconds / 60));

/** Pair phones with a code and a QR code, and remove paired phones. */
export function Phones({ people }: { people: Person[] }) {
  const { t, format } = useI18n();
  const phones = useResource(phonesApi.list, REFRESH_MS);
  /** The code this page shows. The core gives it out only once. */
  const [pairing, setPairing] = useState<NewPhonePairing>();
  /** Why the last code shown here is over. The core says so, this page never works it out. */
  const [ended, setEnded] = useState<PairingEnd | 'gone'>();
  const [personId, setPersonId] = useState(people[0]?.id ?? 0);
  const { announce } = useShell();
  const personSelect = useRef<HTMLSelectElement>(null);
  const wasShowing = useRef(false);
  const showing = pairing !== undefined && ended === undefined;

  // The form is back in place of the code. The keyboard focus was on what is gone now.
  useEffect(() => {
    if (wasShowing.current && !showing) focusIfLost(personSelect.current);
    wasShowing.current = showing;
  }, [showing]);

  const { data, loadError } = phones;
  useEffect(() => {
    // Without news from the core, nothing is known about the code.
    if (!pairing || !data || loadError !== undefined || data.pairings.some((item) => item.id === pairing.id)) return;
    const reason = data.ended.find((item) => item.id === pairing.id)?.reason;
    // A code that was used can still turn out to be unfinished. After a restart, the core has
    // forgotten the reason, and the one it gave before stays true.
    setEnded((current) => reason ?? current ?? 'gone');
  }, [pairing, data, loadError]);

  // Said when it happens, not again when the language changes.
  const said = useRef(ended);
  useEffect(() => {
    if (ended && said.current !== ended) announce(t.phones.codeEnded[ended]);
    said.current = ended;
  }, [ended, announce, t]);

  async function createCode() {
    let created: NewPhonePairing | undefined;
    const worked = await phones.run(async () => {
      created = await phonesApi.createPairing(personId);
    });
    // Shown only now that the list of open pairings knows it. Before, it would count as over.
    if (created) {
      setPairing(created);
      setEnded(undefined);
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
              onEnd={(id) => void phones.run(() => phonesApi.cancelPairing(id), t.phones.codeEnded.cancelled)}
            />
            {ended && <p className={ended === 'used' ? 'message' : 'message message-notice'}>{t.phones.codeEnded[ended]}</p>}
            {pairing && showing ? (
              <OpenPairing
                key={pairing.id}
                pairing={pairing}
                person={ownerName(people, pairing.person_id, t)}
                secondsLeft={
                  loadError === undefined ? data.pairings.find((item) => item.id === pairing.id)?.seconds_left : undefined
                }
                // The code stays on the screen until the core has ended it.
                onCancel={() => void phones.run(() => phonesApi.cancelPairing(pairing.id))}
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
  onEnd(id: number): void;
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
            actions={<ActionButton label={t.phones.endCode} item={person} onClick={() => onEnd(code.id)} />}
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
        <QrCode value={pairingLink({ address, code: pairing.code })} label={t.phones.qr(person)} />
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
