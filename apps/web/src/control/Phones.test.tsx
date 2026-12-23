import { fireEvent, screen, waitFor } from '@testing-library/react';
import { expect, test } from 'vitest';
import { button, clickAndConfirm, mockCore, press, renderPanel } from '../test/core';
import type { Person } from './api';
import { Phones } from './Phones';

const people: Person[] = [
  { id: 1, name: 'Alex', role: 'owner', voice_enabled: true, voice_samples: 3 },
  { id: 2, name: 'Sara', role: 'adult', voice_enabled: true, voice_samples: 0 },
];

function mockPhones({ reachable = true, open = true } = {}) {
  const expires = Date.now() / 1000 + 600;
  let paired = false;
  return mockCore({
    '/phones': () => ({
      phones: [{ id: 5, person_id: 1, name: 'Alex iPhone', created_at: 0, last_seen_at: null }],
      pairings: paired && open ? [{ id: 11, person_id: 2, expires_at: expires }] : [],
    }),
    'POST /phones/pairings': () => {
      paired = true;
      return {
        id: 11, person_id: 2, expires_at: expires, code: '042817',
        addresses: ['http://192.168.1.20:8100', 'http://10.0.0.5:8100'], reachable,
      };
    },
  });
}

test('creates a pairing for a person and shows the code with a local QR code', async () => {
  // Anything but the core would fail here, a QR service too.
  const core = mockPhones();
  renderPanel(<Phones people={people} />);

  expect(await screen.findByText('Alex iPhone')).toBeDefined();
  fireEvent.change(screen.getByLabelText('Für'), { target: { value: '2' } });
  fireEvent.click(button('Code erstellen'));

  expect((await screen.findByRole('group', { name: 'Kopplungscode' })).textContent).toBe('042 817');
  expect(screen.getByRole('img', { name: 'QR-Code zum Koppeln für Sara' })).toBeDefined();
  expect(screen.getByText('Gültig noch 10 Minuten. Der Code geht nur einmal.')).toBeDefined();
  await core.received('POST', '/phones/pairings', { person_id: 2 });
  expect(screen.queryByRole('note')).toBeNull();

  fireEvent.change(screen.getByLabelText('Adresse'), { target: { value: 'http://10.0.0.5:8100' } });
  fireEvent.click(screen.getAllByRole('button', { name: 'Abbrechen' })[0]!);
  await core.received('DELETE', '/phones/pairings/11');
  expect(await screen.findByRole('button', { name: 'Code erstellen' })).toBeDefined();
});

test('the keyboard focus follows from the form to the code and back', async () => {
  mockPhones();
  renderPanel(<Phones people={people} />);
  await screen.findByText('Alex iPhone');
  fireEvent.change(screen.getByLabelText('Für'), { target: { value: '2' } });
  press('Code erstellen');
  // Named after the person and described by the code, so a screen reader says both.
  const card = await screen.findByRole('group', { name: 'Code für Sara' });
  await waitFor(() => expect(document.activeElement).toBe(card));
  expect(document.getElementById(card.getAttribute('aria-describedby')!)?.textContent).toBe('042 817');

  press('Abbrechen');
  await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText('Für')));
});

test('warns when phones cannot reach the core', async () => {
  mockPhones({ reachable: false });
  renderPanel(<Phones people={people} />);

  fireEvent.click(await screen.findByRole('button', { name: 'Code erstellen' }));
  expect((await screen.findByRole('note')).textContent).toContain('PEBBO_HOST=0.0.0.0');
});

test('hides the code once the phone used it', async () => {
  const core = mockPhones({ open: false });
  renderPanel(<Phones people={people} />);

  fireEvent.click(await screen.findByRole('button', { name: 'Code erstellen' }));
  await core.received('POST', '/phones/pairings', { person_id: 1 });
  await waitFor(() => expect(button('Code erstellen')).toBeDefined());
  expect(screen.queryByRole('group', { name: 'Kopplungscode' })).toBeNull();
  expect(await screen.findByText('Der Kopplungscode wurde benutzt oder ist abgelaufen.')).toBeDefined();
});

test('removes a paired phone after asking', async () => {
  const core = mockPhones();
  renderPanel(<Phones people={people} />);

  await screen.findByText('Alex iPhone');
  clickAndConfirm('Entkoppeln: Alex iPhone');
  await core.received('DELETE', '/phones/5');
});
