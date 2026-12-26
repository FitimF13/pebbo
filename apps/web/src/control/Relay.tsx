import { useState } from 'react';
import { useI18n } from '../i18n';
import { relayApi, type RelayState, type RelayStatus } from './relayApi';
import { Badge, Entry, Field, FormCard, Panel, RemoveButton, Switch, type Tone } from './ui';
import { useResource, type Run } from './useResource';

const REFRESH_MS = 4000;

const TONES: Record<RelayState, Tone> = {
  off: 'plain',
  connecting: 'plain',
  connected: 'good',
  unreachable: 'notice',
  refused: 'notice',
  replaced: 'bad',
  outdated: 'bad',
  locked: 'bad',
};

/** The way to Pebbo away from home: off until the owner enters a relay and switches it on. */
export function Relay() {
  const { t } = useI18n();
  const resource = useResource(relayApi.read, REFRESH_MS);
  const [address, setAddress] = useState('');

  return (
    <section className="group" aria-label={t.relay.title}>
      <h2>{t.relay.title}</h2>
      <p className="hint">{t.relay.intro}</p>
      <Panel area={t.relay.title} resource={resource}>
        {(relay) => (
          <>
            <Identity identity={relay.identity} run={resource.run} />
            {relay.address ? (
              <ul className="entries" aria-label={t.relay.list}>
                <RelayEntry key={relay.address} relay={relay} run={resource.run} />
              </ul>
            ) : (
              <>
                <p className="group-empty">{t.relay.empty}</p>
                <FormCard
                  title={t.relay.addTitle}
                  submit={t.common.add}
                  ready={address.trim() !== ''}
                  onSubmit={() => resource.run(() => relayApi.save('', address.trim(), false), t.relay.added)}
                  onDone={() => setAddress('')}
                >
                  <Field label={t.relay.address} grow>
                    <input
                      value={address}
                      onChange={(event) => setAddress(event.target.value)}
                      inputMode="url"
                      autoComplete="off"
                      maxLength={300}
                      placeholder="wss://relay.example.org"
                    />
                  </Field>
                </FormCard>
              </>
            )}
          </>
        )}
      </Panel>
    </section>
  );
}

/** What phones recognise this Pebbo by. A missing one can be created here, and none is ever replaced. */
function Identity({ identity, run }: { identity: RelayStatus['identity']; run: Run }) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);

  async function create() {
    setBusy(true);
    await run(relayApi.createIdentity, t.relay.identityCreated);
    setBusy(false);
  }

  if (identity === 'ready') return <p className="hint">{t.relay.identityReady}</p>;
  if (identity !== 'missing') {
    return (
      <p className="message message-notice" role="note">
        {identity === 'damaged' ? t.relay.identityDamaged : t.relay.identityUnusable}
      </p>
    );
  }
  return (
    <div className="card">
      <p>{t.relay.identityMissing}</p>
      <div className="actions">
        <button type="button" className="button button-primary" disabled={busy} onClick={() => void create()}>
          {t.relay.createIdentity}
        </button>
      </div>
    </div>
  );
}

function RelayEntry({ relay, run }: { relay: RelayStatus; run: Run }) {
  const { t } = useI18n();
  const { address, enabled, state } = relay;
  const problems: Partial<Record<RelayState, string>> = t.relay.problems;

  return (
    <Entry
      title={address}
      badge={<Badge tone={TONES[state]}>{t.relay.states[state]}</Badge>}
      actions={
        <>
          <Switch
            label={t.relay.enabled}
            item={address}
            checked={enabled}
            // It can always be switched off. Without an identity no phone could check whom it talks to.
            disabled={!enabled && relay.identity !== 'ready'}
            onChange={(next) => void run(() => relayApi.save(address, address, next), next ? t.relay.turnedOn : t.relay.turnedOff)}
          />
          <RemoveButton
            label={t.common.remove}
            item={address}
            question={t.relay.removeQuestion(address)}
            onRemove={() => run(() => relayApi.save(address, '', false), t.common.removed)}
          />
        </>
      }
    >
      {problems[state] && <p className="entry-problem">{problems[state]}</p>}
      {relay.admission && (
        <>
          <Field label={t.relay.admission}>
            <input value={relay.admission} readOnly onFocus={(event) => event.target.select()} />
          </Field>
          <p className="entry-meta">{t.relay.admissionHint}</p>
        </>
      )}
    </Entry>
  );
}
