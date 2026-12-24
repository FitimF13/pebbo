import { useEffect, useId, useRef, useState } from 'react';
import { pairingLink, type NewPhonePairing } from '@pebbo/contracts';
import { useI18n } from '../i18n';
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

/** Pair phones with a code and a QR code, and remove paired phones. */
export function Phones({ people }: { people: Person[] }) {
  const { t, format } = useI18n();
  const phones = useResource(phonesApi.list, REFRESH_MS);
  const [pairing, setPairing] = useState<NewPhonePairing>();
  const [personId, setPersonId] = useState(people[0]?.id ?? 0);
  const { announce } = useShell();
  const personSelect = useRef<HTMLSelectElement>(null);
  const wasPairing = useRef(false);

  // The form is back in place of the code. The keyboard focus was on what is gone now.
  useEffect(() => {
    if (wasPairing.current && !pairing) focusIfLost(personSelect.current);
    wasPairing.current = pairing !== undefined;
  }, [pairing]);

  async function createCode() {
    let created: NewPhonePairing | undefined;
    const worked = await phones.run(async () => {
      created = await phonesApi.createPairing(personId);
    });
    // Shown only now that the list of open pairings knows it. Before, it would count as used.
    setPairing(created);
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
                    <p className="entry-meta">{seenText(phone.last_seen_at, t.phones, t, format)}</p>
                  </Entry>
                ))}
              </ul>
            )}
            {pairing ? (
              <OpenPairing
                key={pairing.id}
                pairing={pairing}
                person={ownerName(people, pairing.person_id, t)}
                // Without news from the core, the code counts as still open until it expires.
                open={phones.loadError !== undefined || data.pairings.some((item) => item.id === pairing.id)}
                onOver={() => {
                  setPairing(undefined);
                  announce(t.phones.codeOver);
                }}
                onCancel={() => {
                  setPairing(undefined);
                  void phones.run(() => phonesApi.cancelPairing(pairing.id));
                }}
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

interface OpenPairingProps {
  pairing: NewPhonePairing;
  person: string;
  /** Whether the core still waits for a phone with this code. */
  open: boolean;
  onOver(): void;
  onCancel(): void;
}

function OpenPairing({ pairing, person, open, onOver, onCancel }: OpenPairingProps) {
  const { t } = useI18n();
  const [address, setAddress] = useState(pairing.addresses[0] ?? '');
  const [now, setNow] = useState(() => Date.now());
  const card = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const codeId = useId();

  // Took the place of the form, whose button had the focus.
  useEffect(() => focusIfLost(card.current), []);

  useEffect(() => {
    const interval = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(interval);
  }, []);

  // A pairing is over once the phone used the code or it expired.
  const over = !open || pairing.expires_at * 1000 <= now;
  useEffect(() => {
    if (over) onOver();
  }, [over, onOver]);

  const minutes = Math.max(1, Math.ceil((pairing.expires_at * 1000 - now) / 60_000));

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
        <p className="entry-meta">{t.phones.validFor(minutes)}</p>
        <div className="actions">
          <button type="button" className="button" onClick={onCancel}>
            {t.common.cancel}
          </button>
        </div>
      </div>
    </div>
  );
}
