import { act, fireEvent, screen } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import { setLanguage } from '../i18n';
import { button, clickAndConfirm, mockCore, press, renderPanel } from '../test/core';
import { SETTLE_MS } from './decisions';
import { Instances } from './Instances';
import { INVITE_MS } from './instancesApi';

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
  const core = mockCore({ '/instances': overview, 'POST /instances/handoffs/4': { ...overview.handoffs[0], status: 'sent' } });
  renderPanel(<Instances />);

  expect(await screen.findAllByText('Offerte nachfassen')).toHaveLength(2);
  expect(screen.getByText('http://192.168.1.10:8100')).toBeDefined();
  expect(screen.getByText('Empfangen')).toBeDefined();
  fireEvent.click(button('Freigeben und senden'));
  await core.received('POST', '/instances/handoffs/4', { approve: true });
  expect(await screen.findByText('Die Übergabe ist zugestellt an Zuhause.')).toBeDefined();
});

test.each([
  ['de', 'Freigeben und senden', /Zuhause hat den Empfang nicht bestätigt\. .*nicht nochmal senden/, 'Empfang nicht bestätigt'],
  ['en', 'Approve and send', /Zuhause did not confirm it\. It cannot be sent again/, 'Not confirmed'],
] as const)('says in %s that an approved handoff did not get through', async (language, approve, message, status) => {
  let handoff = overview.handoffs[0]!;
  mockCore({
    '/instances': () => ({ ...overview, handoffs: [handoff] }),
    'POST /instances/handoffs/4': () => (handoff = { ...handoff, status: 'failed' }),
  });
  renderPanel(<Instances />, language);
  await screen.findByText('Alex');
  fireEvent.click(button(approve));
  expect((await screen.findByRole('alert')).textContent).toMatch(message);
  expect(await screen.findByText(status)).toBeDefined();
  // No notice claims the opposite.
  expect(screen.getAllByRole('status').map((element) => element.textContent).join()).not.toMatch(/zugestellt|delivered/);
});

test.each([
  ['de', 'Text nicht gespeichert', 'Empfang nicht bestätigt', /^An Zuhause · [^·]+$/],
  ['en', 'Text not stored', 'Not confirmed', /^To Zuhause · [^·]+$/],
] as const)('names in %s a closed handoff that keeps no text and no person', async (language, title, status, meta) => {
  const closed = { ...overview.handoffs[0]!, person: '', content: '', status: 'failed' };
  mockCore({ '/instances': { ...overview, handoffs: [closed, overview.handoffs[1]] } });
  renderPanel(<Instances />, language);

  const entry = (await screen.findByText(title)).closest('li')!;
  expect(entry.querySelector('.entry-title')!.textContent).toBe(`${title} ${status}`);
  expect(entry.querySelector('.entry-meta')!.textContent).toMatch(meta);
  // An entry that still has its text and person shows both as before.
  const kept = screen.getByText('Schlüssel abholen').closest('li')!;
  expect(kept.querySelector('.entry-meta')!.textContent).toMatch(/ · Sara · /);
  expect(screen.getAllByText(title)).toHaveLength(1);
});

test.each([
  ['de', /^«Empfang nicht bestätigt» heisst nicht, dass nichts ankam\. .*Update.*Wiederherstellung.* schon zugestellt sein\. Prüfe/],
  ['en', /^“Not confirmed” does not mean that nothing arrived\. .*update.*restore.* already have been delivered\. Check/],
] as const)('says in %s that an unconfirmed handoff may have arrived', async (language, hint) => {
  // Nothing here shows whether a draft closed by an update (with its text) or by a restore (without) was
  // sent: an earlier core could stop before it noted that, and a backup can be older than the approval.
  const earlier = { ...overview.handoffs[0]!, status: 'failed' };
  mockCore({ '/instances': { ...overview, handoffs: [earlier, { ...earlier, id: 5, person: '', content: '' }] } });
  renderPanel(<Instances />, language);

  const entry = (await screen.findByText('Offerte nachfassen')).closest('li')!;
  expect(entry.querySelector('.entry-meta')!.textContent).toMatch(/ · Alex · /);
  expect(screen.getAllByText(hint)).toHaveLength(1);
  expect(document.body.textContent).not.toMatch(/nie gesendet|never sent/);
});

test('does not explain an unconfirmed handoff where there is none', async () => {
  // A handoff refused here was never a draft of this instance.
  const refused = { ...overview.handoffs[1]!, person: '', content: '', status: 'failed' };
  mockCore({ '/instances': { ...overview, handoffs: [{ ...overview.handoffs[0]!, status: 'sent' }, refused] } });
  renderPanel(<Instances />);

  expect(await screen.findByText('Offerte nachfassen')).toBeDefined();
  expect(screen.queryByText(/heisst nicht, dass nichts ankam/)).toBeNull();
});

test('a double click approves only the handoff that was read', async () => {
  vi.useFakeTimers();
  let handoffs = [
    overview.handoffs[0]!,
    { ...overview.handoffs[0]!, id: 5, person: 'Sara', content: 'Gehaltsliste mitbringen' },
  ];
  const decide = (id: number) => () => {
    handoffs = handoffs.map((handoff) => (handoff.id === id ? { ...handoff, status: 'sent' } : handoff));
    return handoffs.find((handoff) => handoff.id === id);
  };
  const core = mockCore({
    '/instances': () => ({ ...overview, handoffs }),
    'POST /instances/handoffs/4': decide(4),
    'POST /instances/handoffs/5': decide(5),
  });
  renderPanel(<Instances />);
  await act(() => vi.advanceTimersByTimeAsync(10));
  const approve = () => screen.getAllByRole('button', { name: 'Freigeben und senden' });
  const sent = () => core.calls.filter((call) => call.method === 'POST').map((call) => call.url);

  approve()[0]!.focus();
  fireEvent.click(approve()[0]!);
  // While it is on its way, neither of the two can be decided.
  expect(approve().map((element) => element.getAttribute('aria-disabled'))).toEqual(['true', 'true']);
  fireEvent.click(approve()[1]!);
  await act(() => vi.advanceTimersByTimeAsync(10));
  // The second one moved up, right under the pointer.
  expect(approve()).toHaveLength(1);
  fireEvent.click(approve()[0]!);
  fireEvent.click(button('Ablehnen'));
  await act(() => vi.advanceTimersByTimeAsync(SETTLE_MS - 100));
  fireEvent.click(approve()[0]!);
  expect(sent()).toEqual(['/instances/handoffs/4']);
  expect(document.activeElement?.textContent).toContain('Gehaltsliste mitbringen');

  await act(() => vi.advanceTimersByTimeAsync(200));
  expect(approve()[0]!.getAttribute('aria-disabled')).toBe('false');
  fireEvent.click(approve()[0]!);
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(sent()).toEqual(['/instances/handoffs/4', '/instances/handoffs/5']);
});

test('an invitation disappears once it was used or is over', async () => {
  vi.useFakeTimers();
  const state = { ...overview, handoffs: [] };
  mockCore({ '/instances': () => state, 'POST /instances/invite': { code: '123456' } });
  renderPanel(<Instances />);
  await act(() => vi.advanceTimersByTimeAsync(10));
  const code = () => screen.queryByRole('group', { name: 'Code für die andere Instanz' })?.textContent;

  press('Code erzeugen');
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(code()).toBe('123456');
  expect(screen.getByText('Gültig zehn Minuten, für eine Instanz.')).toBeDefined();
  await act(() => vi.advanceTimersByTimeAsync(INVITE_MS - 5000));
  // Another language does not make the code last longer.
  act(() => setLanguage('en'));
  act(() => setLanguage('de'));
  expect(code()).toBe('123456');
  await act(() => vi.advanceTimersByTimeAsync(5000));
  expect(code()).toBeUndefined();
  expect(screen.getByText('Der letzte Code ist abgelaufen.')).toBeDefined();

  press('Code erzeugen');
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(code()).toBe('123456');
  state.peers = [...state.peers, { id: 2, name: 'Atelier', address: 'http://192.168.1.11:8100', created_at: 0 }];
  await act(() => vi.advanceTimersByTimeAsync(4100));
  expect(code()).toBeUndefined();
  expect(screen.getByText('Die andere Instanz ist verbunden.')).toBeDefined();
});

test('rejects, invites and disconnects in English', async () => {
  const core = mockCore({
    '/instances': overview,
    'POST /instances/handoffs/4': { ...overview.handoffs[0], status: 'rejected' },
    'POST /instances/invite': { code: '123456' },
  });
  renderPanel(<Instances />, 'en');

  expect(await screen.findByText('Alex')).toBeDefined();
  fireEvent.click(button('Reject'));
  await core.received('POST', '/instances/handoffs/4', { approve: false });
  fireEvent.click(button('Create code'));
  expect((await screen.findByRole('group', { name: 'Code for the other instance' })).textContent).toBe('123456');
  clickAndConfirm('Disconnect: the instance named Zuhause');
  expect(await screen.findByText('The instance is now disconnected: Zuhause.')).toBeDefined();
});
