import { fireEvent, screen } from '@testing-library/react';
import { expect, test } from 'vitest';
import { button, clickAndConfirm, mockCore, renderPanel } from '../test/core';
import { Instances } from './Instances';

const overview = {
  name: 'Büro',
  address: 'http://10.0.0.5:8100',
  peers: [{ id: 1, name: 'Zuhause', address: 'http://192.168.1.10:8100', created_at: 0 }],
  handoffs: [
    { id: 4, peer: 'Zuhause', direction: 'out', person: 'Alex', content: 'Offerte nachfassen', status: 'pending', created_at: 0 },
    { id: 3, peer: 'Zuhause', direction: 'in', person: 'Sara', content: 'Schlüssel abholen', status: 'received', created_at: 0 },
  ],
};

test('shows a pending handoff and approves it', async () => {
  const core = mockCore({ '/instances': overview, 'POST /instances/handoffs/4': {} });
  renderPanel(<Instances />);

  expect(await screen.findAllByText('Offerte nachfassen')).toHaveLength(2);
  expect(screen.getByText('http://192.168.1.10:8100')).toBeDefined();
  expect(screen.getByText('Empfangen')).toBeDefined();
  fireEvent.click(button('Freigeben und senden'));
  await core.received('POST', '/instances/handoffs/4', { approve: true });
  expect(await screen.findByText('Übergabe freigegeben.')).toBeDefined();
});

test('rejects, invites and disconnects in English', async () => {
  const core = mockCore({
    '/instances': overview,
    'POST /instances/handoffs/4': {},
    'POST /instances/invite': { code: '123456' },
  });
  renderPanel(<Instances />, 'en');

  expect(await screen.findByText('Alex')).toBeDefined();
  fireEvent.click(button('Reject'));
  await core.received('POST', '/instances/handoffs/4', { approve: false });
  fireEvent.click(button('Create code'));
  expect((await screen.findByRole('group', { name: 'Code for the other instance' })).textContent).toBe('123456');
  clickAndConfirm('Disconnect: Zuhause');
  expect(await screen.findByText('Zuhause is disconnected.')).toBeDefined();
});
