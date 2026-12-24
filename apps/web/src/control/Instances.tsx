import { useEffect, useRef, useState } from 'react';
import { useI18n } from '../i18n';
import { useDecisions } from './decisions';
import { CodeInput } from './Devices';
import { INVITE_MS, instancesApi, type Handoff, type InstancesOverview, type Peer } from './instancesApi';
import { Badge, Entry, FaceNote, Field, Fill, FormCard, Panel, RemoveButton, type Tone } from './ui';
import { useResource, type Run } from './useResource';

const REFRESH_MS = 4000;

const TONES: Record<Handoff['status'], Tone> = {
  pending: 'notice',
  sent: 'good',
  received: 'good',
  rejected: 'plain',
  failed: 'bad',
};

/** Two Pebbos, for example at home and at the office: pairing and handoffs with approval. */
export function Instances() {
  const { t } = useI18n();
  const resource = useResource(instancesApi.overview, REFRESH_MS);
  return (
    <Panel area={t.control.sections.instances.label} resource={resource}>
      {(overview) => (
        <>
          <Approvals handoffs={overview.handoffs} run={resource.run} />
          <Peers overview={overview} run={resource.run} />
          <Invite peers={overview.peers} run={resource.run} />
          <Connect run={resource.run} />
          {overview.handoffs.length > 0 && (
            <section className="group" aria-label={t.instances.handoffs}>
              <h2>{t.instances.handoffs}</h2>
              <ul className="entries">
                {overview.handoffs.map((handoff) => (
                  <HandoffEntry key={handoff.id} handoff={handoff} />
                ))}
              </ul>
              {overview.handoffs.some(({ status, direction }) => status === 'failed' && direction === 'out') && (
                <p className="hint">{t.instances.unconfirmed}</p>
              )}
            </section>
          )}
        </>
      )}
    </Panel>
  );
}

function Approvals({ handoffs, run }: { handoffs: Handoff[]; run: Run }) {
  const { t } = useI18n();
  const pending = handoffs.filter((handoff) => handoff.status === 'pending' && handoff.direction === 'out');
  const { locked, decide } = useDecisions(pending.map((handoff) => handoff.id));
  if (pending.length === 0) return null;
  return (
    <section className="requests" aria-label={t.instances.approvals}>
      {pending.map((handoff) => (
        <div key={handoff.id} className="request">
          <p>
            <Fill
              text={t.instances.wantsToSend}
              values={{ person: <strong>{handoff.person}</strong>, peer: <strong>{handoff.peer}</strong> }}
            />
          </p>
          <blockquote className="handoff-content">{handoff.content}</blockquote>
          <div className="actions">
            <button
              type="button"
              className="button button-primary"
              aria-disabled={locked}
              onClick={() => decide(() => run(() => instancesApi.approve(handoff.id), t.instances.delivered(handoff.peer)))}
            >
              {t.instances.approve}
            </button>
            <button
              type="button"
              className="button"
              aria-disabled={locked}
              onClick={() => decide(() => run(() => instancesApi.reject(handoff.id), t.instances.rejected))}
            >
              {t.instances.reject}
            </button>
          </div>
        </div>
      ))}
    </section>
  );
}

function Peers({ overview, run }: { overview: InstancesOverview; run: Run }) {
  const { t } = useI18n();
  return (
    <>
      {overview.peers.length === 0 ? (
        <FaceNote face="curious" title={t.instances.emptyTitle}>
          {t.instances.empty}
        </FaceNote>
      ) : (
        <ul className="entries" aria-label={t.instances.list}>
          {overview.peers.map((peer) => (
            <Entry
              key={peer.id}
              title={peer.name}
              actions={
                <RemoveButton
                  label={t.instances.disconnect}
                  item={t.instances.named(peer.name)}
                  question={t.instances.disconnectQuestion(peer.name)}
                  onRemove={() => run(() => instancesApi.remove(peer.id), t.instances.disconnected(peer.name))}
                />
              }
            >
              <p className="entry-meta">{peer.address}</p>
            </Entry>
          ))}
        </ul>
      )}
      <p className="hint">
        <Fill
          text={t.instances.about}
          values={{ name: <strong>{overview.name}</strong>, address: <span className="address">{overview.address}</span> }}
        />
      </p>
    </>
  );
}

/** A code for another instance. It disappears once it was used or can no longer be used. */
function Invite({ peers, run }: { peers: Peer[]; run: Run }) {
  const { t } = useI18n();
  const [code, setCode] = useState<string>();
  const [over, setOver] = useState<'inviteExpired' | 'inviteUsed'>();
  const knownPeers = useRef(new Set<number>());
  const used = code !== undefined && peers.some((peer) => !knownPeers.current.has(peer.id));

  useEffect(() => {
    if (code === undefined) return;
    const timeout = window.setTimeout(() => {
      setCode(undefined);
      setOver('inviteExpired');
    }, INVITE_MS);
    return () => window.clearTimeout(timeout);
  }, [code]);

  useEffect(() => {
    if (!used) return;
    setCode(undefined);
    setOver('inviteUsed');
  }, [used]);

  return (
    <FormCard
      title={t.instances.inviteTitle}
      submit={t.instances.createCode}
      ready
      onSubmit={() =>
        run(async () => {
          const invitation = await instancesApi.invite();
          knownPeers.current = new Set(peers.map((peer) => peer.id));
          setCode(invitation.code);
        })
      }
    >
      <div className="field field-grow" role="status">
        {code ? (
          <>
            <p className="code" role="group" aria-label={t.instances.inviteCode}>
              {code}
            </p>
            <p className="field-hint">{t.instances.inviteValid}</p>
          </>
        ) : (
          <p>{t.instances[over ?? 'inviteText']}</p>
        )}
      </div>
    </FormCard>
  );
}

function Connect({ run }: { run: Run }) {
  const { t } = useI18n();
  const [address, setAddress] = useState('');
  const [code, setCode] = useState('');
  return (
    <FormCard
      title={t.instances.connectTitle}
      submit={t.instances.connect}
      ready={code.length === 6 && address.trim() !== ''}
      onSubmit={() => run(() => instancesApi.connect(address.trim(), code), t.instances.connected)}
      onDone={() => {
        setAddress('');
        setCode('');
      }}
    >
      <Field label={t.instances.address} grow>
        <input
          value={address}
          onChange={(event) => setAddress(event.target.value)}
          inputMode="url"
          autoComplete="off"
          placeholder="http://192.168.1.10:8100"
        />
      </Field>
      <Field label={t.instances.peerCode}>
        <CodeInput value={code} onChange={setCode} />
      </Field>
    </FormCard>
  );
}

function HandoffEntry({ handoff }: { handoff: Handoff }) {
  const { t, format } = useI18n();
  const direction = handoff.direction === 'out' ? t.instances.to(handoff.peer) : t.instances.from(handoff.peer);
  return (
    <Entry title={handoff.content || t.instances.noText} badge={<Badge tone={TONES[handoff.status]}>{t.instances.status[handoff.status]}</Badge>}>
      {/* Closing clears the text and the person, except in entries from before private handoffs. */}
      <p className="entry-meta">
        {[direction, handoff.person, format.dateTime(handoff.created_at)].filter(Boolean).join(' · ')}
      </p>
    </Entry>
  );
}
