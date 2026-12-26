import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, test } from 'vitest';
import { button, clickAndConfirm, mockCore, press, refuse, renderPanel } from '../test/core';
import type { Person } from './api';
import { Providers } from './Providers';
import type { Preview, Provider } from './providersApi';

const people: Person[] = [
  { id: 1, name: 'Alex', role: 'owner', voice_enabled: true, voice_samples: 3, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'control centre' },
  { id: 2, name: 'Kim', role: 'child', voice_enabled: true, voice_samples: 3, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'phone' },
  { id: 3, name: 'Robin', role: 'adult', voice_enabled: true, voice_samples: 3, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'phone' },
];
const provider: Provider = {
  id: 4,
  name: 'Beispiel',
  base_url: 'https://provider.example/v1',
  host: 'provider.example',
  model: 'large',
  enabled: false,
  consents: [],
  last_answer: null,
  last_error: null,
};
const agreed: Provider = {
  ...provider,
  enabled: true,
  consents: [{ person_id: 3, agreed_at: 1_766_000_000, daily_limit: 10, by_itself: false, used_today: 4, locked: false }],
  last_answer: { person_id: 3, host: 'provider.example', at: 1_766_000_100, seconds: 1.44, outcome: 'answered', status: 200 },
  last_error: { person_id: 3, host: 'provider.example', at: 1_766_000_200, seconds: 0.2, outcome: 'refused', status: 401 },
};
const preview: Preview = {
  kind: 'hard',
  reason: 'general',
  on_request: true,
  by_itself: true,
  url: 'https://provider.example/v1/chat/completions',
  content: '{"model": "large"}',
  seen: 'shown-1',
};

test('nothing is there at first, and a new provider is turned off', async () => {
  const core = mockCore({ '/providers': [] });
  renderPanel(<Providers people={people} />, 'en');

  expect(await screen.findByText('No provider added. Everything stays at home.')).toBeDefined();
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: ' Beispiel ' } });
  fireEvent.change(screen.getByLabelText('Address of the interface'), { target: { value: 'https://provider.example/v1' } });
  expect(button('Add').disabled).toBe(true);
  fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'large' } });
  core.answers['/providers'] = [provider];
  fireEvent.click(button('Add'));

  await core.received('POST', '/providers', { name: 'Beispiel', base_url: 'https://provider.example/v1', model: 'large' });
  expect(await screen.findByText('Turned off')).toBeDefined();
  expect(screen.getByText('Nobody has agreed yet. Nothing goes out.')).toBeDefined();
  expect((screen.getByRole('switch', { name: 'Allowed: Beispiel' }) as HTMLInputElement).checked).toBe(false);
});

test('consent comes only after the preview of what would go out, and never from a child', async () => {
  const core = mockCore({ '/providers': [provider], 'POST /providers/4/preview': preview });
  renderPanel(<Providers people={people} />, 'en');

  await screen.findByText('Turned off');
  press('Give consent: Beispiel');
  expect(screen.queryByLabelText('Own key (API key)')).toBeNull();
  fireEvent.click(button('Show preview'));

  const ways = await screen.findByRole('list', { name: 'What would happen with this question' });
  expect(within(ways).getAllByRole('listitem').map((way) => way.textContent)).toEqual([
    'With “Ask outside” in front: It would go out.',
    'By itself, if that is turned on: It would go out.',
  ]);
  expect(screen.getByText('{"model": "large"}')).toBeDefined();
  expect(screen.getByText('Exactly this would go to https://provider.example/v1/chat/completions:')).toBeDefined();
  await core.received('POST', '/providers/4/preview', { question: 'Ask outside why the sky is blue during the day and red in the evening' });

  const person = screen.getByLabelText('For') as HTMLSelectElement;
  expect(within(person).getAllByRole('option').map((option) => option.textContent)).toEqual(['Alex', 'Robin']);
  fireEvent.change(person, { target: { value: '3' } });
  const key = screen.getByLabelText('Own key (API key)') as HTMLInputElement;
  expect(key.type).toBe('password');
  expect(button('Agree').disabled).toBe(true);
  fireEvent.change(key, { target: { value: 'synthetic-key' } });
  for (const outside of ['0', '201', '1.5', '']) {
    fireEvent.change(screen.getByLabelText('Questions per day'), { target: { value: outside } });
    expect(button('Agree').disabled, outside).toBe(true);
  }
  fireEvent.change(screen.getByLabelText('Questions per day'), { target: { value: '5' } });
  // Off unless the person turns it on, with a clear word about what Pebbo cannot do.
  const byItself = screen.getByRole('switch', { name: /^Hard questions also by itself/ }) as HTMLInputElement;
  expect(byItself.checked).toBe(false);
  expect(screen.getByText(/^Pebbo does not recognise everything private\./)).toBeDefined();
  fireEvent.click(button('Agree'));

  const consent = { key: 'synthetic-key', seen: 'shown-1', daily_limit: 5, by_itself: false };
  await core.received('PUT', '/providers/4/people/3', consent);
  expect(await screen.findByText('The consent has been saved: Robin.')).toBeDefined();
  // The form goes, and the key with it.
  await waitFor(() => expect(screen.queryByLabelText('Own key (API key)')).toBeNull());
});

test('says why a question would stay at home', async () => {
  const stays = { ...preview, kind: 'private', reason: 'name', on_request: false, by_itself: false };
  mockCore({ '/providers': [provider], 'POST /providers/4/preview': stays });
  renderPanel(<Providers people={people} />);

  await screen.findByText('Ausgeschaltet');
  press('Einwilligung geben: Beispiel');
  fireEvent.click(button('Vorschau zeigen'));
  expect(await screen.findByText('Sie enthält einen Namen oder etwas, das wie einer aussieht.')).toBeDefined();
  expect(screen.getAllByText('Sie bliebe zu Hause.')).toHaveLength(2);
});

test('a refused consent says why and keeps what was typed', async () => {
  mockCore({
    '/providers': [provider],
    'POST /providers/4/preview': preview,
    'PUT /providers/4/people/1': refuse(400, 'Dieser Schlüssel gehört schon zu einer anderen Person. Jede Person braucht ihren eigenen.'),
  });
  renderPanel(<Providers people={people} />, 'en');

  await screen.findByText('Turned off');
  press('Give consent: Beispiel');
  fireEvent.click(button('Show preview'));
  const key = (await screen.findByLabelText('Own key (API key)')) as HTMLInputElement;
  fireEvent.change(key, { target: { value: 'synthetic-key' } });
  fireEvent.click(button('Agree'));
  expect((await screen.findByRole('alert')).textContent).toContain('This key already belongs to another person. Each person needs their own.');
  expect(key.value).toBe('synthetic-key');
});

test('shows destination, use, the last answer and error, and withdraws at once', async () => {
  const core = mockCore({ '/providers': [agreed] });
  renderPanel(<Providers people={people} />, 'en');

  expect(await screen.findByText('Destination: https://provider.example/v1')).toBeDefined();
  expect(screen.getByText('Turned on')).toBeDefined();
  expect(screen.getByText(/^Last answer: .+, took 1\.4 s$/)).toBeDefined();
  expect(screen.getByText(/^Last error: .+, refused \(401\)$/)).toBeDefined();
  expect(screen.getByRole('list', { name: 'Consents for Beispiel' }).textContent).toContain('4 of at most 10 questions today');

  core.answers['/providers'] = [{ ...agreed, consents: [] }];
  press('Withdraw: Robin, Beispiel');
  await core.received('DELETE', '/providers/4/people/3');
  expect(await screen.findByText('The consent has been withdrawn: Robin.')).toBeDefined();
  expect(await screen.findByText('Nobody has agreed yet. Nothing goes out.')).toBeDefined();
});

test('hard questions go by themselves only after a second switch', async () => {
  const core = mockCore({ '/providers': [agreed] });
  renderPanel(<Providers people={people} />, 'en');

  const byItself = (await screen.findByRole('switch', { name: 'Hard questions also by itself: Robin, Beispiel' })) as HTMLInputElement;
  expect(byItself.checked).toBe(false);
  core.answers['/providers'] = [{ ...agreed, consents: [{ ...agreed.consents[0], by_itself: true }] }];
  fireEvent.click(byItself);
  await core.received('PATCH', '/providers/4/people/3', { by_itself: true });
  expect(await screen.findByText('Hard questions now also go out by themselves: Robin.')).toBeDefined();
  await waitFor(() => expect(byItself.checked).toBe(true));
  fireEvent.click(byItself);
  await core.received('PATCH', '/providers/4/people/3', { by_itself: false });
});

test('turns a provider off and removes it after a question', async () => {
  const core = mockCore({ '/providers': [agreed] });
  renderPanel(<Providers people={people} />, 'en');

  fireEvent.click(await screen.findByRole('switch', { name: 'Allowed: Beispiel' }));
  await core.received('PATCH', '/providers/4', { enabled: false });
  expect(await screen.findByText('This provider is turned off: Beispiel.')).toBeDefined();
  clickAndConfirm('Remove: Beispiel');
  await core.received('DELETE', '/providers/4');
});

test('the log says who, when, where, how long and how it ended', async () => {
  const requests = [agreed.last_error, { ...agreed.last_answer, person_id: null, seconds: null, outcome: 'open', status: null }];
  mockCore({ '/providers': [agreed], '/providers/requests': requests });
  renderPanel(<Providers people={people} />, 'en');

  await screen.findByText('Turned on');
  press('Log');
  const log = await screen.findByRole('list', { name: 'Log' });
  const [refused, open] = within(log).getAllByRole('listitem').map((item) => item.textContent);
  expect(refused).toMatch(/^Robin .+ · provider\.example · 0\.2 s · refused \(401\)$/);
  expect(open).toMatch(/^Unknown .+ · provider\.example · – · still running$/);
});
