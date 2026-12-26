import { useState, type FormEvent } from 'react';
import { useI18n, type Messages } from '../i18n';
import { computeApi, ollamaUrl, type ComputeDevice } from './computeApi';
import { ActionButton, Badge, Entry, FaceNote, Field, FormCard, Panel, RemoveButton } from './ui';
import { useResource, type Run } from './useResource';

const REFRESH_MS = 5000;

function statusText(device: ComputeDevice, t: Messages): string {
  if (device.needs_address) return t.compute.needsAddress;
  if (device.active) return t.compute.thinksHere;
  if (device.reachable === null) return t.compute.checking;
  return device.reachable ? t.compute.standby : t.compute.unreachable;
}

/** Where the owner enters the address of a computer again, after an update that no longer accepts the stored one. */
function NewAddress({ device, run }: { device: ComputeDevice; run: Run }) {
  const { t } = useI18n();
  const [address, setAddress] = useState('');

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!address.trim()) return;
    if (await run(() => computeApi.setAddress(device.id, ollamaUrl(address)), t.compute.addressSaved(device.name))) setAddress('');
  }

  return (
    <form className="inline-form" onSubmit={(event) => void save(event)}>
      <input
        aria-label={t.compute.newAddress(device.name)}
        value={address}
        onChange={(event) => setAddress(event.target.value)}
        inputMode="url"
        autoComplete="off"
        placeholder="http://192.168.1.30"
      />
      <button type="submit" className="button button-primary" disabled={!address.trim()}>
        {t.compute.saveAddress}
      </button>
    </form>
  );
}

/** The computers Pebbo thinks on, in the order Pebbo tries them. */
export function Compute() {
  const { t } = useI18n();
  const resource = useResource(computeApi.list, REFRESH_MS);
  const [name, setName] = useState('');
  const [address, setAddress] = useState('');
  const [model, setModel] = useState('pebbo-ministral');

  return (
    <Panel area={t.control.sections.compute.label} resource={resource}>
      {(devices) => (
        <>
          {devices.length === 0 ? (
            <FaceNote face="curious" title={t.compute.emptyTitle}>
              {t.compute.empty}
            </FaceNote>
          ) : (
            <ol className="entries" aria-label={t.compute.list}>
              {devices.map((device, index) => (
                <Entry
                  key={device.id}
                  mark={<span className="rank">{index + 1}</span>}
                  title={device.name}
                  badge={device.active && <Badge tone="good">{t.compute.active}</Badge>}
                  actions={
                    <>
                      {index > 0 && (
                        <ActionButton
                          label={t.compute.moveUp}
                          item={device.name}
                          onClick={() => void resource.run(() => computeApi.move(device.id, index - 1), t.compute.movedUp(device.name))}
                        />
                      )}
                      {device.removable && (
                        <RemoveButton
                          label={t.common.remove}
                          item={device.name}
                          question={t.compute.removeQuestion(device.name)}
                          onRemove={() => resource.run(() => computeApi.remove(device.id), t.common.removed)}
                        />
                      )}
                    </>
                  }
                >
                  <p className={device.reachable === false || device.needs_address ? 'entry-problem' : 'entry-meta'}>{statusText(device, t)}</p>
                  <p className="entry-meta">{device.needs_address ? device.model : `${device.model} · ${device.base_url}`}</p>
                  {device.needs_address && <NewAddress device={device} run={resource.run} />}
                </Entry>
              ))}
            </ol>
          )}
          <FormCard
            title={t.compute.addTitle}
            submit={t.common.add}
            ready={name.trim() !== '' && address.trim() !== '' && model.trim() !== ''}
            onSubmit={() => resource.run(() => computeApi.add(name.trim(), ollamaUrl(address), model.trim()), t.compute.added(name.trim()))}
            onDone={() => {
              setName('');
              setAddress('');
            }}
            note={<p className="hint">{t.compute.hint}</p>}
          >
            <Field label={t.common.name}>
              <input value={name} onChange={(event) => setName(event.target.value)} maxLength={40} placeholder={t.compute.nameExample} />
            </Field>
            <Field label={t.compute.address} grow>
              <input
                value={address}
                onChange={(event) => setAddress(event.target.value)}
                inputMode="url"
                autoComplete="off"
                placeholder="http://192.168.1.30"
              />
            </Field>
            <Field label={t.compute.model}>
              <input value={model} onChange={(event) => setModel(event.target.value)} />
            </Field>
          </FormCard>
        </>
      )}
    </Panel>
  );
}
