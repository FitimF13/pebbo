import { useState, type FormEvent, type ReactNode } from 'react';
import { useI18n, type Messages } from '../i18n';
import { integrationsApi, type Integration, type IntegrationPermission } from './integrationsApi';
import { ActionButton, Badge, CoreMessage, Entry, FaceNote, Field, FormCard, Panel, RemoveButton, Switch, type Tone } from './ui';
import { useResource, type Run } from './useResource';

/** The core checks integrations on its own. This only reads what it found. */
const REFRESH_MS = 5000;

const TONES: Record<Integration['status']['state'], Tone> = { connected: 'good', error: 'bad', disabled: 'plain' };

function statusText({ status }: Integration, t: Messages): ReactNode {
  if (status.state === 'disabled') return t.integrations.disabled;
  if (status.state === 'error') return status.message ? <CoreMessage text={status.message} written="de" /> : t.integrations.notConnected;
  const tools = t.integrations.tools(status.tools.length);
  return status.live_context ? `${tools} · ${t.integrations.liveContext}` : tools;
}

const isConnected = ({ status }: Integration) => status.state === 'connected';

const isAddress = (text: string) => /^https?:\/\/\S+$/.test(text);

/**
 * The host of an address, which is what a public address is allowed for. Written as the core
 * says it in `allowed_host`: as the browser reads it, in lower case and without the brackets
 * of an IPv6 address, which the browser already brings into its short form.
 */
function hostOf(text: string): string {
  try {
    return new URL(text.trim()).hostname.toLowerCase().replace(/^\[(.*)\]$/, '$1');
  } catch {
    return '';
  }
}

/** MCP servers such as Home Assistant, whose tools Pebbo uses like its own. */
export function Integrations() {
  const { t } = useI18n();
  const resource = useResource(integrationsApi.list, REFRESH_MS);
  return (
    <Panel area={t.control.sections.integrations.label} resource={resource}>
      {(integrations) => (
        <>
          {integrations.length === 0 ? (
            <FaceNote face="curious" title={t.integrations.emptyTitle}>
              {t.integrations.empty}
            </FaceNote>
          ) : (
            <ul className="entries" aria-label={t.integrations.list}>
              {integrations.map((integration) => (
                <IntegrationEntry key={integration.id} integration={integration} run={resource.run} />
              ))}
            </ul>
          )}
          <AddIntegration run={resource.run} />
        </>
      )}
    </Panel>
  );
}

function PermissionSelect({ value, label, onChange }: { value: IntegrationPermission; label?: string; onChange(value: IntegrationPermission): void }) {
  const { t } = useI18n();
  return (
    <select aria-label={label} value={value} onChange={(event) => onChange(event.target.value as IntegrationPermission)}>
      {(['everyone', 'household', 'owner'] as const).map((option) => (
        <option key={option} value={option}>
          {t.integrations.permissions[option]}
        </option>
      ))}
    </select>
  );
}

function IntegrationEntry({ integration, run }: { integration: Integration; run: Run }) {
  const { t } = useI18n();
  const [token, setToken] = useState<string>();
  const [address, setAddress] = useState<string>();
  /** The address the entry had when its form was opened. What is typed is meant for that server only. */
  const [tokenShown, setTokenShown] = useState('');
  const [addressShown, setAddressShown] = useState('');
  const [addressToken, setAddressToken] = useState('');
  /** What the owner chose in the address form for the host that is typed there, if anything. */
  const [addressPublic, setAddressPublic] = useState<boolean>();
  const { id, name, status, url: shown } = integration;
  if (token && tokenShown !== shown) setToken('');
  if (addressToken && addressShown !== shown) setAddressToken('');
  // A public address is allowed for one host: the one the core says it is stored for, also
  // while the entry is switched off or one the core does not connect to. Another host starts
  // without it, and so does an entry whose address names no host clearly.
  const allowPublic = addressPublic ?? (integration.allowed_host !== null && address !== undefined && hostOf(address) === integration.allowed_host);

  function closeAddress() {
    setAddress(undefined);
    setAddressToken('');
    setAddressPublic(undefined);
  }

  function typeAddress(next: string) {
    if (address !== undefined && hostOf(next) !== hostOf(address)) setAddressPublic(undefined);
    setAddress(next);
  }

  /**
   * A new address is a server the owner has not named yet, so the core drops that word with it.
   * The stored token is never sent along: the core keeps it with its address and asks for the
   * token of the new one, unless only the path for Assist on the same server is corrected.
   * Whether a public address is allowed is said when the owner used the switch for the host
   * that is typed here, and when the switch shows something else than what is stored: then
   * it is off, and off is what holds after saving. Only on the host it is stored for the
   * page says nothing, and the core keeps what was allowed by its own reading.
   */
  async function saveAddress(event: FormEvent) {
    event.preventDefault();
    const next = address?.trim();
    if (!next || !isAddress(next)) return;
    const given = addressToken.trim();
    const change = {
      shown: addressShown,
      url: next,
      ...(addressPublic === undefined && allowPublic === integration.allow_public ? {} : { allow_public: allowPublic }),
      ...(given ? { token: given } : {}),
    };
    if (await run(() => integrationsApi.update(id, change), t.common.saved)) closeAddress();
  }

  async function saveToken(event: FormEvent) {
    event.preventDefault();
    const next = token?.trim();
    if (!next) return;
    if (await run(() => integrationsApi.update(id, { shown: tokenShown, token: next }), t.common.saved)) setToken(undefined);
  }

  return (
    <Entry
      title={name}
      badge={<Badge tone={TONES[status.state]}>{t.integrations.states[status.state]}</Badge>}
      actions={
        <>
          <PermissionSelect
            label={t.integrations.whoMayUse(name)}
            value={integration.permission}
            onChange={(permission) => void run(() => integrationsApi.update(id, { shown, permission }), t.common.saved)}
          />
          <ActionButton
            label={t.integrations.reconnect}
            item={name}
            onClick={() =>
              void run(
                () => integrationsApi.refresh(id),
                (now) => (isConnected(now) ? t.integrations.nowConnected(name) : t.integrations.stillNotConnected(name)),
              )
            }
          />
          <ActionButton
            label={integration.enabled ? t.integrations.turnOff : t.integrations.turnOn}
            item={name}
            onClick={() => void run(() => integrationsApi.update(id, { shown, enabled: !integration.enabled }), t.common.saved)}
          />
          <ActionButton
            label={integration.home_assistant ? t.integrations.notHome : t.integrations.nameHome}
            item={name}
            onClick={() => void run(() => integrationsApi.update(id, { shown, home_assistant: !integration.home_assistant }), t.common.saved)}
          />
          <ActionButton
            label={address === undefined ? t.integrations.changeAddress : t.common.cancel}
            item={name}
            expanded={address !== undefined}
            onClick={() => {
              if (address !== undefined) return closeAddress();
              setAddressShown(shown);
              setAddress(shown);
            }}
          />
          <ActionButton
            label={token === undefined ? t.integrations.changeToken : t.common.cancel}
            item={name}
            expanded={token !== undefined}
            onClick={() => {
              setTokenShown(shown);
              setToken(token === undefined ? '' : undefined);
            }}
          />
          <RemoveButton
            key={shown} // A question about another address goes away.
            label={t.common.remove}
            item={name}
            question={t.integrations.removeQuestion(name)}
            onRemove={() => run(() => integrationsApi.remove(id, shown), t.common.removed)}
          />
        </>
      }
    >
      <p className={status.state === 'error' ? 'entry-problem' : 'entry-meta'}>{statusText(integration, t)}</p>
      {status.state === 'connected' && status.message && (
        <p className="entry-problem"><CoreMessage text={status.message} written="de" /></p>
      )}
      <p className="entry-meta">
        {integration.url} · {integration.has_token ? t.integrations.hasToken : t.integrations.noToken}
      </p>
      {integration.public_host && <p className="entry-meta">{t.integrations.publicHost(integration.public_host)}</p>}
      <p className="entry-meta">{integration.home_assistant ? t.integrations.isHome : t.integrations.isNotHome}</p>
      {((address !== undefined && addressShown !== shown) || (token !== undefined && tokenShown !== shown)) && (
        <p className="entry-problem" role="alert">{t.integrations.moved}</p>
      )}
      {address !== undefined && addressShown === shown && (
        <form className="inline-form" onSubmit={(event) => void saveAddress(event)}>
          <input
            aria-label={t.integrations.newAddress}
            value={address}
            onChange={(event) => typeAddress(event.target.value)}
            maxLength={300}
            inputMode="url"
            autoComplete="off"
            autoFocus
          />
          {integration.has_token && (
            <input
              type="password"
              aria-label={t.integrations.addressToken(name)}
              placeholder={t.integrations.addressTokenExample}
              value={addressToken}
              onChange={(event) => setAddressToken(event.target.value)}
              autoComplete="off"
            />
          )}
          <Switch
            label={t.integrations.allowPublic}
            item={name}
            hint={t.integrations.addressPublicHint}
            checked={allowPublic}
            onChange={setAddressPublic}
          />
          <button
            type="submit"
            className="button button-primary"
            disabled={!isAddress(address.trim()) || (address.trim() === integration.url && allowPublic === integration.allow_public)}
          >
            {t.common.save}
          </button>
        </form>
      )}
      {token !== undefined && tokenShown === shown && (
        <form className="inline-form" onSubmit={(event) => void saveToken(event)}>
          <input
            type="password"
            aria-label={t.integrations.newToken}
            value={token}
            onChange={(event) => setToken(event.target.value)}
            autoComplete="off"
            autoFocus
          />
          <button type="submit" className="button button-primary" disabled={!token.trim()}>
            {t.common.save}
          </button>
        </form>
      )}
    </Entry>
  );
}

function AddIntegration({ run }: { run: Run }) {
  const { t } = useI18n();
  const [name, setName] = useState('Home Assistant');
  const [url, setUrl] = useState('');
  const [token, setToken] = useState('');
  const [permission, setPermission] = useState<IntegrationPermission>('household');
  const [allowPublic, setAllowPublic] = useState(false);
  const [home, setHome] = useState(false);

  return (
    <FormCard
      title={t.integrations.addTitle}
      submit={t.common.add}
      ready={name.trim() !== '' && isAddress(url.trim())}
      onSubmit={() =>
        run(
          () => integrationsApi.add({ name: name.trim(), url: url.trim(), token: token.trim(), permission, allow_public: allowPublic, home_assistant: home }),
          (added) => (isConnected(added) ? t.integrations.added(added.name) : t.integrations.addedOnly(added.name)),
        )
      }
      onDone={() => {
        setToken('');
        setUrl('');
      }}
      note={<p className="hint">{t.integrations.hint}</p>}
    >
      <Field label={t.common.name}>
        <input value={name} onChange={(event) => setName(event.target.value)} maxLength={40} />
      </Field>
      <Field label={t.integrations.address} grow>
        <input
          value={url}
          onChange={(event) => setUrl(event.target.value)}
          maxLength={300}
          inputMode="url"
          autoComplete="off"
          placeholder="https://home.example.net:8123/api/mcp/assist"
        />
      </Field>
      <Field label={t.integrations.token} grow>
        <input
          type="password"
          value={token}
          onChange={(event) => setToken(event.target.value)}
          autoComplete="off"
          placeholder={t.integrations.tokenExample}
        />
      </Field>
      <Field label={t.integrations.permission}>
        <PermissionSelect value={permission} onChange={setPermission} />
      </Field>
      <Switch label={t.integrations.home} hint={t.integrations.homeHint} checked={home} onChange={setHome} />
      <Switch label={t.integrations.allowPublic} hint={t.integrations.allowPublicHint} checked={allowPublic} onChange={setAllowPublic} />
    </FormCard>
  );
}
