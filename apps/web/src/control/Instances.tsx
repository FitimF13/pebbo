import { useState } from 'react';
import { useI18n } from '../i18n';
import { CodeInput } from './Devices';
import { instancesApi, type Handoff, type InstancesOverview } from './instancesApi';
import { Badge, Entry, FaceNote, Field, Fill, FormCard, Panel, RemoveButton, type Tone } from './ui';
import { useResource, type Resource } from './useResource';

const REFRESH_MS = 4000;

type Run = Resource<unknown>['run'];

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
    <Panel resource={resource}>
      {(overview) => (
        <>
          <Approvals handoffs={overview.handoffs} run={resource.run} />
          <Peers overview={overview} run={resource.run} />
          <Invite run={resource.run} />
          <Connect run={resource.run} />
          {overview.handoffs.length > 0 && (
            <section className="group" aria-label={t.instances.handoffs}>
              <h2>{t.instances.handoffs}</h2>
              <ul className="entries">
                {overview.handoffs.map((handoff) => (
                  <HandoffEntry key={handoff.id} handoff={handoff} />
                ))}
              </ul>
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
              onClick={() => void run(() => instancesApi.decide(handoff.id, true), t.instances.approved)}
            >
              {t.instances.approve}
            </button>
            <button type="button" className="button" onClick={() => void run(() => instancesApi.decide(handoff.id, false), t.instances.rejected)}>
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
                  item={peer.name}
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

function Invite({ run }: { run: Run }) {
  const { t } = useI18n();
  const [code, setCode] = useState<string>();
  return (
    <FormCard
      title={t.instances.inviteTitle}
      submit={t.instances.createCode}
      ready
      onSubmit={() => run(async () => setCode((await instancesApi.invite()).code))}
    >
      <div className="field field-grow" role="status">
        {code ? (
          <p className="code" role="group" aria-label={t.instances.inviteCode}>
            {code}
          </p>
        ) : (
          <p>{t.instances.inviteText}</p>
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
    <Entry title={handoff.content} badge={<Badge tone={TONES[handoff.status]}>{t.instances.status[handoff.status]}</Badge>}>
      <p className="entry-meta">
        {direction} · {handoff.person} · {format.dateTime(handoff.created_at)}
      </p>
    </Entry>
  );
}
