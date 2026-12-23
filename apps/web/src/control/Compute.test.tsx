import { fireEvent, screen } from '@testing-library/react';
import { expect, test } from 'vitest';
import { button, clickAndConfirm, mockCore, renderPanel } from '../test/core';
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
  expect(await screen.findByText('Dieser Computer moved up one place.')).toBeDefined();

  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Laptop' } });
  fireEvent.change(screen.getByLabelText('Address with Ollama'), { target: { value: 'http://192.168.1.40' } });
  fireEvent.click(button('Add'));
  expect(await screen.findByText('Laptop is added.')).toBeDefined();
  expect(core.calls.find((call) => call.method === 'POST' && call.body)?.body).toMatchObject({
    name: 'Laptop',
    base_url: 'http://192.168.1.40:11434/v1',
  });

  clickAndConfirm('Remove: Gaming-PC');
  expect(await screen.findByText('Removed.')).toBeDefined();
});
