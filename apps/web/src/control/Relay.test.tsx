import { fireEvent, screen } from '@testing-library/react';
import { expect, test } from 'vitest';
import { button, clickAndConfirm, mockCore, refuse, renderPanel } from '../test/core';
import { Relay } from './Relay';
import type { RelayStatus } from './relayApi';

const address = 'wss://relay.example.org';
const none: RelayStatus = { enabled: false, address: '', state: 'off', admission: '', identity: 'missing' };
const entered: RelayStatus = { ...none, address, admission: `${'r'.repeat(22)}:${'0'.repeat(64)}`, identity: 'ready' };

const allowed = () => screen.getByRole('switch', { name: `Erlaubt: ${address}` }) as HTMLInputElement;

test('says what to do without an identity, and creates only a missing one', async () => {
  const core = mockCore({ '/relay': none });
  renderPanel(<Relay />);

  expect(await screen.findByText(/hat noch keine Identität/)).toBeDefined();
  core.answers['/relay'] = { ...none, identity: 'ready' };
  fireEvent.click(button('Identität anlegen'));
  await core.received('POST', '/relay/identity');
  expect(await screen.findByText(/Kopple sie mit dem QR-Code neu/)).toBeDefined();
  expect(screen.queryByRole('button', { name: 'Identität anlegen' })).toBeNull();
});

test.each(['damaged', 'unusable'] as const)('a %s identity cannot be replaced here', async (identity) => {
  mockCore({ '/relay': { ...entered, identity } });
  renderPanel(<Relay />);

  expect((await screen.findByRole('note')).textContent).toContain('Zu Hause geht alles weiter.');
  expect(screen.queryByRole('button', { name: 'Identität anlegen' })).toBeNull();
  expect(allowed().disabled).toBe(true);
});

test('a relay is entered switched off, switched on by the owner and removed again', async () => {
  const core = mockCore({ '/relay': { ...none, identity: 'ready' } });
  renderPanel(<Relay />);

  fireEvent.change(await screen.findByLabelText('Adresse'), { target: { value: ` ${address} ` } });
  core.answers['/relay'] = entered;
  fireEvent.click(button('Hinzufügen'));
  await core.received('PUT', '/relay', { shown: '', address, enabled: false });
  expect(await screen.findByText('Ausgeschaltet')).toBeDefined();
  expect(screen.getByDisplayValue(entered.admission)).toBeDefined();

  core.answers['/relay'] = { ...entered, enabled: true, state: 'refused' };
  fireEvent.click(allowed());
  await core.received('PUT', '/relay', { shown: address, address, enabled: true });
  expect(await screen.findByText('Noch nicht zugelassen')).toBeDefined();
  expect(screen.getByText(/Der Betreiber muss die Zeile unten eintragen/)).toBeDefined();

  core.answers['/relay'] = { ...none, identity: 'ready' };
  clickAndConfirm(`Entfernen: ${address}`);
  await core.received('PUT', '/relay', { shown: address, address: '', enabled: false });
  expect(await screen.findByText(/Kein Relay eingetragen/)).toBeDefined();
});

test('a refused address stays in the form and is explained in English', async () => {
  mockCore({
    '/relay': { ...none, identity: 'ready' },
    'PUT /relay': refuse(422, 'Die Adresse muss mit wss:// beginnen.'),
  });
  renderPanel(<Relay />, 'en');

  fireEvent.change(await screen.findByLabelText('Address'), { target: { value: 'https://relay.example.org' } });
  fireEvent.click(button('Add'));
  expect((await screen.findByRole('alert')).textContent).toContain('The address must start with wss://.');
  expect(screen.getByDisplayValue('https://relay.example.org')).toBeDefined();
});

test('a change to what another window replaced is refused and shows what is there now', async () => {
  const other = 'wss://other.example.org';
  const core = mockCore({
    '/relay': entered,
    'PUT /relay': refuse(409, 'Das Relay wurde inzwischen geändert. Sieh es dir noch einmal an.'),
  });
  renderPanel(<Relay />, 'en');

  const allowedHere = await screen.findByRole('switch');
  core.answers['/relay'] = { ...entered, address: other };
  fireEvent.click(allowedHere);
  expect((await screen.findByRole('alert')).textContent).toContain('The relay was changed in the meantime.');
  expect(await screen.findByText(other)).toBeDefined();
});
