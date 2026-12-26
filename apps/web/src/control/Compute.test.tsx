import { fireEvent, screen } from '@testing-library/react';
import { expect, test } from 'vitest';
import { button, clickAndConfirm, mockCore, refuse, renderPanel } from '../test/core';
import { Compute } from './Compute';

const devices = [
  { id: 2, name: 'Gaming-PC', base_url: 'http://192.168.1.30:11434/v1', model: 'pebbo-large', reachable: false, active: false, removable: true },
  { id: 1, name: 'Dieser Computer', base_url: 'http://127.0.0.1:11434/v1', model: 'pebbo-ministral', reachable: true, active: true, removable: false },
];

test('shows the order, moves a computer up, adds and removes one', async () => {
  const core = mockCore({ '/compute': devices });
  renderPanel(<Compute />, 'en');

  expect(await screen.findByText('Not reachable')).toBeDefined();
  expect(screen.getByText('Pebbo is thinking here right now')).toBeDefined();
  expect(screen.queryByRole('button', { name: 'Move up: Gaming-PC' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Remove: Dieser Computer' })).toBeNull();
  fireEvent.click(button('Move up: Dieser Computer'));
  expect(await screen.findByText('Moved up one place: Dieser Computer.')).toBeDefined();
  expect(core.calls.find((call) => call.method === 'PATCH')?.body).toEqual({ position: 0 });

  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Laptop' } });
  fireEvent.change(screen.getByLabelText('Address with Ollama'), { target: { value: 'http://192.168.1.40' } });
  fireEvent.click(button('Add'));
  expect(await screen.findByText('Added: Laptop.')).toBeDefined();
  expect(core.calls.find((call) => call.method === 'POST' && call.body)?.body).toMatchObject({
    name: 'Laptop',
    base_url: 'http://192.168.1.40:11434/v1',
  });

  clickAndConfirm('Remove: Gaming-PC');
  expect(await screen.findByText('Removed.')).toBeDefined();
});

test('moving the third computer up targets the second position', async () => {
  const core = mockCore({ '/compute': [...devices, { ...devices[0], id: 3, name: 'Laptop' }] });
  renderPanel(<Compute />, 'en');
  fireEvent.click(await screen.findByRole('button', { name: 'Move up: Laptop' }));
  expect(await screen.findByText('Moved up one place: Laptop.')).toBeDefined();
  expect(core.calls.find((call) => call.method === 'PATCH')?.body).toEqual({ position: 1 });
});

test('a computer whose stored address is no longer accepted gets its address entered again', async () => {
  // The core gives out no address for it, so there is none to show.
  const waiting = { id: 3, name: 'Alter PC', base_url: '', model: 'pebbo-large', reachable: false, active: false, removable: true, needs_address: true };
  const core = mockCore({ '/compute': [devices[1], waiting] });
  renderPanel(<Compute />, 'en');

  expect(await screen.findByText('Not used: Pebbo no longer accepts the stored address. Enter it again or remove the computer.')).toBeDefined();
  expect(screen.getByText('pebbo-large')).toBeDefined();
  // Only this computer asks for an address.
  expect(screen.getAllByRole('button', { name: 'Save address' })).toHaveLength(1);
  expect(button('Save address').disabled).toBe(true);
  expect(button('Remove: Alter PC')).toBeDefined();

  fireEvent.change(screen.getByLabelText('New address with Ollama for Alter PC'), { target: { value: ' http://192.168.1.30 ' } });
  fireEvent.click(button('Save address'));

  expect(await screen.findByText('Address saved: Alter PC.')).toBeDefined();
  await core.received('PUT', '/compute/3/address', { base_url: 'http://192.168.1.30:11434/v1' });
});

test('an address the core refuses stays in the field', async () => {
  const waiting = { id: 3, name: 'Alter PC', base_url: '', model: 'pebbo-large', reachable: false, active: false, removable: true, needs_address: true };
  mockCore({
    '/compute': [waiting],
    'PUT /compute/3/address': refuse(400, 'Rechner müssen im Heimnetz oder im privaten VPN sein.'),
  });
  renderPanel(<Compute />, 'en');

  const field = (await screen.findByLabelText('New address with Ollama for Alter PC')) as HTMLInputElement;
  fireEvent.change(field, { target: { value: 'http://8.8.8.8' } });
  fireEvent.click(button('Save address'));

  expect((await screen.findByRole('alert')).textContent).toContain('Computers must be on the home network or in the private VPN.');
  expect(field.value).toBe('http://8.8.8.8');
});
