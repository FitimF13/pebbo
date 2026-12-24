import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import { button, clickAndConfirm, mockCore, refuse, renderPanel } from '../test/core';
import { Integrations } from './Integrations';
import type { Integration } from './integrationsApi';

const homeAssistant: Integration = {
  id: 1,
  name: 'Home Assistant',
  url: 'http://192.168.1.20:8123/api/mcp',
  permission: 'household',
  enabled: true,
  allow_public: false,
  home_assistant: true,
  has_token: true,
  public_host: null,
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
  status: { state: 'error', message: 'Der Server hat den Zugangstoken abgelehnt.', tools: [], live_context: false, checked_at: 0 },
};

test('shows status, permission and allowed public hosts, never a token', async () => {
  mockCore({ '/integrations': [homeAssistant, broken] });
  renderPanel(<Integrations />);

  expect(await screen.findByText('2 Werkzeuge · kennt den Zustand der Geräte')).toBeDefined();
  expect(screen.getByText('Der Server hat den Zugangstoken abgelehnt.')).toBeDefined();
  expect(screen.getByText('Öffentliche Adresse erlaubt: 203.0.113.9')).toBeDefined();
  expect(screen.getByText('http://192.168.1.20:8123/api/mcp · Token gespeichert')).toBeDefined();
  expect(screen.getByText('https://203.0.113.9/mcp · Kein Token')).toBeDefined();
  expect((screen.getByLabelText('Wer darf Werkstatt benutzen') as HTMLSelectElement).value).toBe('owner');
  expect(screen.getByText('Gilt als Home Assistant dieses Haushalts')).toBeDefined();
  expect(screen.getByText('Gilt nicht als Home Assistant: jede Aktion wartet auf eine Freigabe')).toBeDefined();
});

test('names a server as the Home Assistant of the household only when the owner says so', async () => {
  const core = mockCore({ '/integrations': [homeAssistant, broken] });
  renderPanel(<Integrations />);

  fireEvent.click(await screen.findByRole('button', { name: 'Als Home Assistant führen: Werkstatt' }));
  await core.received('PATCH', '/integrations/2', { home_assistant: true });
  fireEvent.click(button('Nicht mehr als Home Assistant führen: Home Assistant'));
  await core.received('PATCH', '/integrations/1', { home_assistant: false });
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
  fireEvent.change(screen.getByLabelText('Adresse des MCP-Servers'), { target: { value: 'http://192.168.1.20:8123/api/mcp' } });
  const token = screen.getByLabelText('Zugangstoken') as HTMLInputElement;
  fireEvent.change(token, { target: { value: 'secret' } });
  expect(token.type).toBe('password');
  fireEvent.click(screen.getByRole('switch', { name: /Das ist das Home Assistant dieses Haushalts/ }));
  fireEvent.click(button('Hinzufügen'));

  await core.received('POST', '/integrations', {
    name: 'Home Assistant',
    url: 'http://192.168.1.20:8123/api/mcp',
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

test('changes permission, reconnects, switches off and removes', async () => {
  const core = mockCore({ '/integrations': [homeAssistant], 'POST /integrations/1/refresh': homeAssistant });
  renderPanel(<Integrations />);

  fireEvent.change(await screen.findByLabelText('Wer darf Home Assistant benutzen'), { target: { value: 'owner' } });
  await core.received('PATCH', '/integrations/1', { permission: 'owner' });
  fireEvent.click(button('Neu verbinden: Home Assistant'));
  await core.received('POST', '/integrations/1/refresh');
  fireEvent.click(button('Ausschalten: Home Assistant'));
  await core.received('PATCH', '/integrations/1', { enabled: false });
  fireEvent.click(button('Token ändern: Home Assistant'));
  fireEvent.change(screen.getByLabelText('Neuer Token für Home Assistant'), { target: { value: 'new-token' } });
  fireEvent.click(button('Speichern'));
  await core.received('PATCH', '/integrations/1', { token: 'new-token' });
  // Once it is stored, the token is gone from the page.
  await waitFor(() => expect(screen.queryByLabelText('Neuer Token für Home Assistant')).toBeNull());
  clickAndConfirm('Entfernen: Home Assistant');
  await core.received('DELETE', '/integrations/1');
});
