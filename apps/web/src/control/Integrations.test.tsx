import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import { button, clickAndConfirm, mockCore, refuse, renderPanel } from '../test/core';
import { Integrations } from './Integrations';
import type { Integration } from './integrationsApi';

const homeAssistant: Integration = {
  id: 1,
  name: 'Home Assistant',
  url: 'http://192.168.1.20:8123/api/mcp/assist',
  permission: 'household',
  enabled: true,
  allow_public: false,
  home_assistant: true,
  has_token: true,
  public_host: null,
  allowed_host: null,
  status: {
    state: 'connected',
    message: '',
    tools: ['home_assistant_HassTurnOn', 'home_assistant_HassTurnOff'],
    live_context: true,
    checked_at: 0,
  },
};

const broken: Integration = {
  ...homeAssistant,
  id: 2,
  name: 'Werkstatt',
  url: 'https://203.0.113.9/mcp',
  permission: 'owner',
  has_token: false,
  allow_public: true,
  home_assistant: false,
  public_host: '203.0.113.9',
  allowed_host: '203.0.113.9',
  status: { state: 'error', message: 'Der Server hat den Zugangstoken abgelehnt.', tools: [], live_context: false, checked_at: 0 },
};

test('a connected server shows its tool name warning alongside usable tools', async () => {
  const status = { ...homeAssistant.status, message: 'Werkzeuge mit mehrdeutigen Namen wurden übersprungen. Gib Servern oder Werkzeugen am Anfang unterschiedliche Namen und verbinde sie erneut.' };
  mockCore({ '/integrations': [{ ...homeAssistant, status }] });
  renderPanel(<Integrations />, 'en');
  expect(await screen.findByText(/Give servers or tools distinct names near the beginning and reconnect/)).toBeDefined();
  expect(screen.getByText(/2 tools/)).toBeDefined();
});

test.each(['https://203.0.113.9/mcp?…', 'https://…@203.0.113.9/mcp'])('an address with a hidden part is used as the core shows it and says what to do: %s', async (shown) => {
  const message = 'Gesperrt: Die Adresse enthält vor dem @ oder hinter ? oder # einen Teil, der ein Schlüssel sein kann. Pebbo sendet ihn nicht und zeigt ihn nicht an. Trage die https://-Adresse ohne diesen Teil ein und einen neuen Schlüssel als Zugangstoken. Lösche danach den alten auf dem Server.';
  const entry: Integration = { ...broken, url: shown, public_host: null, status: { ...broken.status, message } };
  const core = mockCore({ '/integrations': [entry], 'PATCH /integrations/2': entry });
  renderPanel(<Integrations />, 'en');
  expect(await screen.findByText(/^Blocked: the address has a part before the @ or after \? or # that can be a key/)).toBeDefined();
  expect(screen.getByText(`${shown} · No token`)).toBeDefined();
  fireEvent.click(button('Change address: Werkstatt'));
  fireEvent.change(screen.getByLabelText('New address for this integration'), { target: { value: 'https://203.0.113.9/mcp' } });
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/2', { shown, url: 'https://203.0.113.9/mcp' });
});

test('shows status, permission and allowed public hosts, never a token', async () => {
  mockCore({ '/integrations': [homeAssistant, broken] });
  renderPanel(<Integrations />);

  expect(await screen.findByText('2 Werkzeuge · kennt den Zustand der Geräte')).toBeDefined();
  expect(screen.getByText('Der Server hat den Zugangstoken abgelehnt.')).toBeDefined();
  expect(screen.getByText('Öffentliche Adresse erlaubt: 203.0.113.9')).toBeDefined();
  expect(screen.getByText('http://192.168.1.20:8123/api/mcp/assist · Token gespeichert')).toBeDefined();
  expect(screen.getByText('https://203.0.113.9/mcp · Kein Token')).toBeDefined();
  expect((screen.getByLabelText('Wer darf Werkstatt benutzen') as HTMLSelectElement).value).toBe('owner');
  expect(screen.getByText('Gilt als Home Assistant dieses Haushalts')).toBeDefined();
  expect(screen.getByText('Gilt nicht als Home Assistant: jede Aktion wartet auf eine Freigabe')).toBeDefined();
});

test('names a server as the Home Assistant of the household only when the owner says so', async () => {
  const core = mockCore({ '/integrations': [homeAssistant, broken] });
  renderPanel(<Integrations />);

  fireEvent.click(await screen.findByRole('button', { name: 'Als Home Assistant führen: Werkstatt' }));
  await core.received('PATCH', '/integrations/2', { shown: broken.url, home_assistant: true });
  fireEvent.click(button('Nicht mehr als Home Assistant führen: Home Assistant'));
  await core.received('PATCH', '/integrations/1', { shown: homeAssistant.url, home_assistant: false });
});

test('translates what the core says about an integration', async () => {
  mockCore({ '/integrations': [broken] });
  renderPanel(<Integrations />, 'en');
  expect(await screen.findByText('The server rejected the access token.')).toBeDefined();
});

test('follows the connection by itself and marks words it cannot translate', async () => {
  vi.useFakeTimers();
  const status = (message: string) => [{ ...broken, status: { ...broken.status, message } }];
  const core = mockCore({ '/integrations': status('Noch nicht verbunden.') });
  renderPanel(<Integrations />, 'en');
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(screen.getByText('Not connected yet.')).toBeDefined();
  core.answers['/integrations'] = status('Etwas ganz Neues.');
  await act(() => vi.advanceTimersByTimeAsync(5100));
  expect(screen.getByText('Etwas ganz Neues.').lang).toBe('de');
  core.answers['/integrations'] = [homeAssistant];
  await act(() => vi.advanceTimersByTimeAsync(5100));
  expect(screen.getByText('2 tools · knows the state of the devices')).toBeDefined();
});

test('says whether reconnecting and adding really led to a connection', async () => {
  const core = mockCore({ '/integrations': [broken], 'POST /integrations/2/refresh': broken, 'POST /integrations': broken });
  renderPanel(<Integrations />);
  await screen.findByText('Werkstatt');
  fireEvent.click(button('Neu verbinden: Werkstatt'));
  expect(await screen.findByText('Die Verbindung hat nicht geklappt: Werkstatt. Der Grund steht beim Eintrag.')).toBeDefined();
  core.answers['POST /integrations/2/refresh'] = { ...broken, status: homeAssistant.status };
  fireEvent.click(button('Neu verbinden: Werkstatt'));
  expect(await screen.findByText('Verbunden: Werkstatt.')).toBeDefined();

  fireEvent.change(screen.getByLabelText('Adresse des MCP-Servers'), { target: { value: 'https://203.0.113.9/mcp' } });
  fireEvent.click(button('Hinzufügen'));
  expect(await screen.findByText('Hinzugefügt, aber noch nicht verbunden: Werkstatt. Der Grund steht beim Eintrag.')).toBeDefined();
});

test('adds Home Assistant with a token, permission and the public switch off', async () => {
  const core = mockCore({ 'POST /integrations': homeAssistant });
  renderPanel(<Integrations />);

  expect(await screen.findByText('Noch keine Integration')).toBeDefined();
  expect(button('Hinzufügen').disabled).toBe(true);
  fireEvent.change(screen.getByLabelText('Adresse des MCP-Servers'), { target: { value: 'http://192.168.1.20:8123/api/mcp/assist' } });
  const token = screen.getByLabelText('Zugangstoken') as HTMLInputElement;
  fireEvent.change(token, { target: { value: 'secret' } });
  expect(token.type).toBe('password');
  fireEvent.click(screen.getByRole('switch', { name: /Das ist das Home Assistant dieses Haushalts/ }));
  fireEvent.click(button('Hinzufügen'));

  await core.received('POST', '/integrations', {
    name: 'Home Assistant',
    url: 'http://192.168.1.20:8123/api/mcp/assist',
    token: 'secret',
    permission: 'household',
    allow_public: false,
    home_assistant: true,
  });
  await waitFor(() => expect(token.value).toBe(''));
});

test('explains how to allow a public address and keeps the form', async () => {
  mockCore({
    'POST /integrations': refuse(
      400,
      'Diese Adresse liegt nicht im Heimnetz. Erlaube die öffentliche Adresse ausdrücklich, wenn du ihr vertraust.',
    ),
  });
  renderPanel(<Integrations />, 'en');
  const address = (await screen.findByLabelText('Address of the MCP server')) as HTMLInputElement;
  fireEvent.change(address, { target: { value: 'https://203.0.113.9/mcp' } });
  fireEvent.click(button('Add'));
  expect((await screen.findByRole('alert')).textContent).toContain('This address is not on the home network.');
  expect(address.value).toBe('https://203.0.113.9/mcp');
});

const EVERY_ENTITY =
  'Diese Adresse erreicht in Home Assistant alle Entitäten. Verwende die Adresse, die auf /api/mcp/assist endet: Sie enthält nur die Geräte, die für Assist freigegeben sind.';

/** As an earlier version stored it: named as the home's Home Assistant, with the address for every entity. */
const savedEarlier: Integration = {
  ...homeAssistant,
  url: 'http://192.168.1.20:8123/api/mcp',
  status: { state: 'error', message: EVERY_ENTITY, tools: [], live_context: false, checked_at: 0 },
};

test('says in both languages which address a named Home Assistant needs, and keeps the form', async () => {
  mockCore({ 'POST /integrations': refuse(400, EVERY_ENTITY) });
  const { unmount } = renderPanel(<Integrations />, 'en');
  const address = (await screen.findByLabelText('Address of the MCP server')) as HTMLInputElement;
  fireEvent.change(address, { target: { value: 'http://192.168.1.20:8123/api/mcp' } });
  fireEvent.change(screen.getByLabelText('Access token'), { target: { value: 'secret' } });
  fireEvent.click(button('Add'));
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toContain('Use the address that ends in /api/mcp/assist');
  expect(alert.textContent).not.toContain('secret');
  expect(address.value).toBe('http://192.168.1.20:8123/api/mcp');
  unmount();

  mockCore({ '/integrations': [savedEarlier] });
  renderPanel(<Integrations />);
  expect(await screen.findByText(EVERY_ENTITY)).toBeDefined();
});

test('corrects the address of an entry that an earlier version stored', async () => {
  const core = mockCore({ '/integrations': [savedEarlier] });
  renderPanel(<Integrations />, 'en');
  expect(await screen.findByText(/In Home Assistant this address reaches every entity\./)).toBeDefined();

  fireEvent.click(button('Change address: Home Assistant'));
  const address = screen.getByLabelText('New address for this integration') as HTMLInputElement;
  expect(address.value).toBe('http://192.168.1.20:8123/api/mcp');
  expect(button('Save').disabled).toBe(true);
  fireEvent.change(address, { target: { value: ' http://192.168.1.20:8123/api/mcp/assist ' } });
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/1', { shown: savedEarlier.url, url: 'http://192.168.1.20:8123/api/mcp/assist' });
  await waitFor(() => expect(screen.queryByLabelText('New address for this integration')).toBeNull());
});

test('never sends an address elsewhere with the stored token unnoticed', async () => {
  const TOKEN_STAYS =
    'Der gespeicherte Zugangstoken gilt nur für die bisherige Adresse. Gib den Zugangstoken für die neue Adresse neu ein.';
  const core = mockCore({ '/integrations': [homeAssistant, broken], 'PATCH /integrations/1': refuse(400, TOKEN_STAYS) });
  renderPanel(<Integrations />, 'en');

  // The page sends the address alone, and the core says that the stored token does not go along.
  fireEvent.click(await screen.findByRole('button', { name: 'Change address: Home Assistant' }));
  const address = screen.getByLabelText('New address for this integration') as HTMLInputElement;
  const token = screen.getByLabelText('Access token for the new address of Home Assistant') as HTMLInputElement;
  expect(token.type).toBe('password');
  expect(token.value).toBe('');
  fireEvent.change(address, { target: { value: 'http://192.168.1.99:8123/api/mcp/assist' } });
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/1', { shown: homeAssistant.url, url: 'http://192.168.1.99:8123/api/mcp/assist' });
  expect((await screen.findByRole('alert')).textContent).toContain('Enter the access token for the new address again.');
  expect(address.value).toBe('http://192.168.1.99:8123/api/mcp/assist');

  // Only a token typed for the new address is sent with it, and then it is gone from the page.
  delete core.answers['PATCH /integrations/1'];
  fireEvent.change(token, { target: { value: ' new-token ' } });
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/1', { shown: homeAssistant.url, url: 'http://192.168.1.99:8123/api/mcp/assist', token: 'new-token' });
  await waitFor(() => expect(screen.queryByLabelText('New address for this integration')).toBeNull());
  fireEvent.click(button('Change address: Home Assistant'));
  expect((screen.getByLabelText('Access token for the new address of Home Assistant') as HTMLInputElement).value).toBe('');

  // An entry without a stored token has nothing to pass on and asks for none.
  fireEvent.click(button('Change address: Werkstatt'));
  expect(screen.queryByLabelText('Access token for the new address of Werkstatt')).toBeNull();
});

test('allows a public address only for the host it was allowed for', async () => {
  const core = mockCore({ '/integrations': [homeAssistant, broken] });
  renderPanel(<Integrations />, 'en');
  fireEvent.click(await screen.findByRole('button', { name: 'Change address: Werkstatt' }));
  const address = screen.getByLabelText('New address for this integration') as HTMLInputElement;
  const allowed = () => screen.getByRole('switch', { name: 'Allow a public address: Werkstatt' }) as HTMLInputElement;
  expect(allowed().checked).toBe(true);
  expect(screen.getByText('Applies only to the host of this address. For another host it is off until you allow it again.')).toBeDefined();

  // Another path on the same host keeps what the owner allowed for that host.
  fireEvent.change(address, { target: { value: 'https://203.0.113.9/other' } });
  expect(allowed().checked).toBe(true);
  // Another host does not: the switch is off, and the page says what it shows.
  fireEvent.change(address, { target: { value: 'https://198.51.100.7/mcp' } });
  expect(allowed().checked).toBe(false);
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/2', { shown: broken.url, url: 'https://198.51.100.7/mcp', allow_public: false });

  // Switched on for one host, it is off again as soon as the address names another one.
  fireEvent.click(button('Change address: Werkstatt'));
  const again = screen.getByLabelText('New address for this integration') as HTMLInputElement;
  fireEvent.change(again, { target: { value: 'https://198.51.100.7/mcp' } });
  fireEvent.click(allowed());
  expect(allowed().checked).toBe(true);
  fireEvent.change(again, { target: { value: 'https://198.51.100.8/mcp' } });
  expect(allowed().checked).toBe(false);
  fireEvent.click(allowed());
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/2', { shown: broken.url, url: 'https://198.51.100.8/mcp', allow_public: true });

  // A choice for one host is not sent for another host that is typed after it.
  fireEvent.click(button('Change address: Werkstatt'));
  const third = screen.getByLabelText('New address for this integration') as HTMLInputElement;
  fireEvent.change(third, { target: { value: 'https://198.51.100.7/mcp' } });
  fireEvent.click(allowed());
  fireEvent.change(third, { target: { value: 'https://198.51.100.9/mcp' } });
  expect(allowed().checked).toBe(false);
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/2', { shown: broken.url, url: 'https://198.51.100.9/mcp', allow_public: false });
  // On the host the core lets through, the page leaves it to the core.
  fireEvent.click(button('Change address: Werkstatt'));
  fireEvent.change(screen.getByLabelText('New address for this integration'), { target: { value: 'https://203.0.113.9/other' } });
  expect(allowed().checked).toBe(true);
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/2', { shown: broken.url, url: 'https://203.0.113.9/other' });

  // The address as it is can be allowed, or no longer allowed, on its own.
  fireEvent.click(button('Change address: Werkstatt'));
  expect(button('Save').disabled).toBe(true);
  fireEvent.click(allowed());
  expect(button('Save').disabled).toBe(false);
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/2', { shown: broken.url, url: 'https://203.0.113.9/mcp', allow_public: false });

  // A server at home starts with the switch off.
  fireEvent.click(button('Change address: Home Assistant'));
  expect((screen.getByRole('switch', { name: 'Allow a public address: Home Assistant' }) as HTMLInputElement).checked).toBe(false);
});

test.each([
  ['https://mcp.example.com./x', 'https://mcp.example.com/x'],
  ['https://a.example\\@b.example/mcp', 'https://b.example/mcp'],
])('shows what holds after a change away from an earlier address that is read in two ways: %s', async (earlier, corrected) => {
  // Allowed earlier. The core lets no host through for such an address, and says so.
  const old: Integration = { ...broken, url: earlier, public_host: null, allowed_host: null };
  const core = mockCore({ '/integrations': [old] });
  renderPanel(<Integrations />, 'en');
  fireEvent.click(await screen.findByRole('button', { name: 'Change address: Werkstatt' }));
  const allowed = () => screen.getByRole('switch', { name: 'Allow a public address: Werkstatt' }) as HTMLInputElement;
  expect(allowed().checked).toBe(false);

  // Whatever host the page or the core reads in the two addresses: the switch is off, and off is sent.
  fireEvent.change(screen.getByLabelText('New address for this integration'), { target: { value: corrected } });
  expect(allowed().checked).toBe(false);
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/2', { shown: old.url, url: corrected, allow_public: false });

  // Switched on for the corrected address, on is sent.
  fireEvent.click(button('Change address: Werkstatt'));
  fireEvent.change(screen.getByLabelText('New address for this integration'), { target: { value: corrected } });
  fireEvent.click(allowed());
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/2', { shown: old.url, url: corrected, allow_public: true });
});

const off: Integration['status'] = { state: 'disabled', message: '', tools: [], live_context: false, checked_at: 0 };

test.each<[string, Integration, string]>([
  // Switched off: the core lets nothing through, and what was allowed for the host is stored.
  ['switched off', { ...broken, enabled: false, public_host: null, status: off }, 'https://203.0.113.9:8443/other'],
  // The home's Home Assistant at the address for every entity, which the core does not connect to.
  [
    'not connected to',
    { ...broken, url: 'https://203.0.113.9/api/mcp', home_assistant: true, public_host: null },
    'https://203.0.113.9/api/mcp/assist',
  ],
])('shows what is stored for the host of an entry that is %s', async (_, entry, sameHost) => {
  const core = mockCore({ '/integrations': [entry] });
  renderPanel(<Integrations />, 'en');
  fireEvent.click(await screen.findByRole('button', { name: 'Change address: Werkstatt' }));
  const allowed = () => screen.getByRole('switch', { name: 'Allow a public address: Werkstatt' }) as HTMLInputElement;
  // Nothing is let through right now, and the page says so. The switch shows what is stored.
  expect(screen.queryByText('Public address allowed: 203.0.113.9')).toBeNull();
  expect(allowed().checked).toBe(true);
  expect(button('Save').disabled).toBe(true);

  // Another path or port on the same host keeps it, and the page leaves that to the core.
  fireEvent.change(screen.getByLabelText('New address for this integration'), { target: { value: sameHost } });
  expect(allowed().checked).toBe(true);
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/2', { shown: entry.url, url: sameHost });

  // Another host starts without it, and off is what is sent.
  fireEvent.click(button('Change address: Werkstatt'));
  fireEvent.change(screen.getByLabelText('New address for this integration'), { target: { value: 'https://198.51.100.7/mcp' } });
  expect(allowed().checked).toBe(false);
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/2', { shown: entry.url, url: 'https://198.51.100.7/mcp', allow_public: false });

  // Taken back for the host it was stored for, that is sent as well.
  fireEvent.click(button('Change address: Werkstatt'));
  fireEvent.click(allowed());
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/2', { shown: entry.url, url: entry.url, allow_public: false });
});

test.each([
  ['https://[2001:db8:0:0:0:0:0:1]/mcp', '2001:db8:0:0:0:0:0:1'],
  ['https://[2001:db8::1]/mcp', '2001:db8::1'],
])('reads an IPv6 host the same way in its long and its short form: %s', async (url, written) => {
  // The core says the host in its short form and without brackets, however the address is written.
  const entry: Integration = { ...broken, url, public_host: written, allowed_host: '2001:db8::1' };
  const core = mockCore({ '/integrations': [entry] });
  renderPanel(<Integrations />, 'en');
  fireEvent.click(await screen.findByRole('button', { name: 'Change address: Werkstatt' }));
  const address = screen.getByLabelText('New address for this integration') as HTMLInputElement;
  const allowed = () => screen.getByRole('switch', { name: 'Allow a public address: Werkstatt' }) as HTMLInputElement;
  expect(allowed().checked).toBe(true);

  for (const same of ['https://[2001:db8::1]/other', 'https://[2001:DB8:0:0:0:0:0:1]:8443/mcp', 'https://[2001:0db8:0000::0001]/mcp']) {
    fireEvent.change(address, { target: { value: same } });
    expect(allowed().checked).toBe(true);
  }
  // Only another path: nothing is said about what was allowed, so the core keeps it.
  fireEvent.change(address, { target: { value: 'https://[2001:db8::1]/other' } });
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/2', { shown: entry.url, url: 'https://[2001:db8::1]/other' });

  fireEvent.click(button('Change address: Werkstatt'));
  fireEvent.change(screen.getByLabelText('New address for this integration'), { target: { value: 'https://[2001:db8::2]/mcp' } });
  expect(allowed().checked).toBe(false);
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/2', { shown: entry.url, url: 'https://[2001:db8::2]/mcp', allow_public: false });
});

test('changes permission, reconnects, switches off and removes', async () => {
  const core = mockCore({ '/integrations': [homeAssistant], 'POST /integrations/1/refresh': homeAssistant });
  renderPanel(<Integrations />);

  fireEvent.change(await screen.findByLabelText('Wer darf Home Assistant benutzen'), { target: { value: 'owner' } });
  await core.received('PATCH', '/integrations/1', { shown: homeAssistant.url, permission: 'owner' });
  fireEvent.click(button('Neu verbinden: Home Assistant'));
  await core.received('POST', '/integrations/1/refresh');
  fireEvent.click(button('Ausschalten: Home Assistant'));
  await core.received('PATCH', '/integrations/1', { shown: homeAssistant.url, enabled: false });
  fireEvent.click(button('Token ändern: Home Assistant'));
  fireEvent.change(screen.getByLabelText('Neuer Token für diese Integration'), { target: { value: 'new-token' } });
  fireEvent.click(button('Speichern'));
  await core.received('PATCH', '/integrations/1', { shown: homeAssistant.url, token: 'new-token' });
  // Once it is stored, the token is gone from the page.
  await waitFor(() => expect(screen.queryByLabelText('Neuer Token für diese Integration')).toBeNull());
  clickAndConfirm('Entfernen: Home Assistant');
  await core.received('DELETE', '/integrations/1', { shown: homeAssistant.url });
});

test('discards a token that was typed for an address the entry no longer has', async () => {
  vi.useFakeTimers();
  const core = mockCore({ '/integrations': [homeAssistant] });
  renderPanel(<Integrations />, 'en');
  await act(() => vi.advanceTimersByTimeAsync(10));
  fireEvent.click(button('Change token: Home Assistant'));
  fireEvent.change(screen.getByLabelText('New token for this integration'), { target: { value: 'for-the-first' } });
  fireEvent.click(button('Change address: Home Assistant'));
  fireEvent.change(screen.getByLabelText('Access token for the new address of Home Assistant'), { target: { value: 'for-the-first' } });

  // Another page changes the address, and this one reads the list again.
  const moved = { ...homeAssistant, url: 'https://home.example:8123/api/mcp/assist' };
  core.answers['/integrations'] = [moved];
  await act(() => vi.advanceTimersByTimeAsync(5100));
  expect(screen.getByRole('alert').textContent).toContain('The address has changed in the meantime.');
  expect(screen.queryByLabelText('New token for this integration')).toBeNull();
  expect(screen.queryByLabelText('New address for this integration')).toBeNull();

  // Opened again, the fields are empty and belong to the address that is shown now.
  for (const form of ['Cancel: Home Assistant', 'Cancel: Home Assistant']) fireEvent.click(screen.getAllByRole('button', { name: form })[0]!);
  expect(screen.queryByRole('alert')).toBeNull();
  fireEvent.click(button('Change token: Home Assistant'));
  const token = screen.getByLabelText('New token for this integration') as HTMLInputElement;
  expect(token.value).toBe('');
  fireEvent.change(token, { target: { value: 'for-the-second' } });
  vi.useRealTimers();
  fireEvent.click(button('Save'));
  await core.received('PATCH', '/integrations/1', { shown: moved.url, token: 'for-the-second' });
});
