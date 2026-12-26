import { useState, type FormEvent } from 'react';
import { useI18n, type Format, type Messages } from '../i18n';
import { controlApi, type Device } from './api';
import { ActionButton, Badge, Entry, Field, FormCard, Panel, RemoveButton } from './ui';
import { useResource, type Run } from './useResource';

const REFRESH_MS = 4000;
/** Shorter than this, "just now" says more than a number. */
const JUST_NOW_SECONDS = 90;

export function seenText(lastSeen: number | null, texts: { justNow: string; seen(when: string): string }, t: Messages, format: Format): string {
  if (!lastSeen) return t.devices.never;
  return Date.now() / 1000 - lastSeen < JUST_NOW_SECONDS ? texts.justNow : texts.seen(format.ago(lastSeen));
}

/** Pebbo bodies: pair, rename and remove them. */
export function Devices() {
  const { t } = useI18n();
  const devices = useResource(controlApi.devices, REFRESH_MS);
  const [code, setCode] = useState('');

  return (
    <section className="group" aria-label={t.devices.title}>
      <h2>{t.devices.title}</h2>
      <Panel area={t.devices.title} resource={devices}>
        {(items) => {
          const paired = items.filter((device) => device.status === 'paired');
          const waiting = items.some((device) => device.status === 'pending');
          const notes = items.flatMap(({ replaces, drops }) => (replaces ? t.devices.replaces(replaces, (drops ?? []).join(', ')) : []));
          return (
            <>
              {paired.length === 0 ? (
                <p className="group-empty">{t.devices.empty}</p>
              ) : (
                <ul className="entries" aria-label={t.devices.list}>
                  {paired.map((device) => (
                    <DeviceEntry key={device.id} device={device} run={devices.run} />
                  ))}
                </ul>
              )}
              <FormCard
                title={t.devices.pairTitle}
                submit={t.devices.pair}
                ready={code.length === 6}
                onSubmit={() => devices.run(() => controlApi.pairDevice(code), t.devices.paired)}
                onDone={() => setCode('')}
                note={
                  <>
                    <p className="waiting" role="status">
                      {waiting && t.devices.waiting}
                      {[...new Set(notes)].map((note) => ` ${note}`)}
                    </p>
                    <p className="hint">{t.devices.hint}</p>
                  </>
                }
              >
                <Field label={t.devices.code} grow>
                  <CodeInput value={code} onChange={setCode} />
                </Field>
              </FormCard>
            </>
          );
        }}
      </Panel>
    </section>
  );
}

/** Six digits, as the pairing codes of bodies and instances have. */
export function CodeInput({ value, onChange }: { value: string; onChange(value: string): void }) {
  return (
    <input
      value={value}
      onChange={(event) => onChange(event.target.value.replace(/\D/g, '').slice(0, 6))}
      inputMode="numeric"
      autoComplete="one-time-code"
      placeholder="123456"
      className="code-input"
    />
  );
}

function DeviceEntry({ device, run }: { device: Device; run: Run }) {
  const { t, format } = useI18n();
  const [name, setName] = useState<string>();
  const state = device.online ? t.devices.connected : seenText(device.last_seen_at, t.devices, t, format);

  async function rename(event: FormEvent) {
    event.preventDefault();
    const next = name?.trim();
    if (!next) return;
    if (await run(() => controlApi.renameDevice(device.id, next), t.devices.renamed(next))) setName(undefined);
  }

  return (
    <Entry
      title={device.name}
      badge={<Badge tone={device.online ? 'good' : 'plain'}>{device.online ? t.devices.online : t.devices.offline}</Badge>}
      actions={
        <>
          <ActionButton
            label={name === undefined ? t.devices.rename : t.common.cancel}
            item={t.devices.named(device.name)}
            expanded={name !== undefined}
            onClick={() => setName(name === undefined ? device.name : undefined)}
          />
          <RemoveButton
            label={t.common.remove}
            item={t.devices.named(device.name)}
            question={t.devices.removeQuestion(device.name)}
            onRemove={() => run(() => controlApi.removeDevice(device.id), t.common.removed)}
          />
        </>
      }
    >
      <p className="entry-meta">
        {state} · {device.board}
      </p>
      {name !== undefined && (
        <form className="inline-form" onSubmit={(event) => void rename(event)}>
          <input aria-label={t.devices.deviceName} value={name} onChange={(event) => setName(event.target.value)} maxLength={40} autoFocus />
          <button type="submit" className="button button-primary" disabled={!name.trim()}>
            {t.common.save}
          </button>
        </form>
      )}
    </Entry>
  );
}
