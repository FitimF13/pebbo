/**
 * What the page gives a screen reader to say around a new body or instance, which is called "Pebbo"
 * until someone names it. The core joins short transcripts, so the order counts too. These are the
 * usual ways through, judged with a rough model of a screen reader (test/speech.ts).
 */
import { act, fireEvent, screen } from '@testing-library/react';
import { beforeEach, expect, test, vi } from 'vitest';
import { MESSAGES, type Language } from '../i18n';
import { confirm, mockCore, press, refuse, renderPanel, type Call } from '../test/core';
import { joined, listen } from '../test/speech';
import { wakesPebbo } from '../test/wake';
import { Devices } from './Devices';
import { Instances } from './Instances';
import { Integrations } from './Integrations';

const languages: Language[] = ['de', 'en'];
const wait = (ms = 10) => act(() => vi.advanceTimersByTimeAsync(ms));
const body = (id: number) => ({ id, name: 'Pebbo', board: 'esp-box-3', status: 'paired', online: true, last_seen_at: 0 });
const peer = (id: number) => ({ id, name: 'Pebbo', address: `http://192.168.1.${id}:8100`, created_at: 0 });

function expectQuiet(said: string[], ...parts: string[]) {
  // The model has heard what matters here, with the name in it.
  expect(said.join(' ')).toContain('Pebbo');
  for (const part of parts) expect(said.some((text) => text.includes(part)), `${part} in ${said.join(' | ')}`).toBe(true);
  expect(joined(said).filter(wakesPebbo)).toEqual([]);
}

beforeEach(() => void vi.useFakeTimers());

test.each(languages)('removing a body in %s: no, an error, yes', async (language) => {
  const { common, devices: texts, errors } = MESSAGES[language];
  const remove = common.actionOn(common.remove, texts.named('Pebbo'));
  let devices = [body(3)];
  const core = mockCore({ '/devices': () => devices, 'DELETE /devices/3': refuse(500) });
  renderPanel(<Devices />, language);
  await wait();

  let said = listen(language);
  press(remove);
  confirm(common.cancel);
  await wait();
  expectQuiet(said, texts.removeQuestion('Pebbo'), remove);

  said = listen(language);
  press(remove);
  confirm(common.remove);
  await wait();
  press(common.actionOn(common.dismiss, texts.title));
  await wait();
  expectQuiet(said, errors.server, remove);

  core.answers['DELETE /devices/3'] = () => void (devices = []);
  said = listen(language);
  press(remove);
  confirm(common.remove);
  await wait();
  expectQuiet(said, remove, common.removed, texts.title);
});

test.each(languages)('removing one of two bodies and renaming the other in %s', async (language) => {
  const { common, devices: texts } = MESSAGES[language];
  let devices = [{ ...body(3), name: 'Test' }, body(4)];
  mockCore({ '/devices': () => devices, 'DELETE /devices/3': () => void (devices = [body(4)]) });
  renderPanel(<Devices />, language);
  await wait();
  const said = listen(language);
  press(common.actionOn(common.remove, texts.named('Test')));
  confirm(common.remove);
  await wait();
  press(common.actionOn(texts.rename, texts.named('Pebbo')));
  fireEvent.submit(screen.getByLabelText(texts.deviceName).closest('form')!);
  await wait();
  expectQuiet(said, common.removed, common.listGoesOn('Pebbo'), texts.deviceName, texts.renamed('Pebbo'));
});

test.each(languages)('handing over to an instance and disconnecting it in %s', async (language) => {
  const { common, instances: texts } = MESSAGES[language];
  let peers = [peer(1), peer(2)];
  let handoffs = [{ id: 4, peer: 'Pebbo', direction: 'out', person: 'Alex', content: 'Testnotiz', status: 'pending', created_at: 0 }];
  mockCore({
    '/instances': () => ({ name: 'Test', address: 'http://192.168.1.9:8100', peers, handoffs }),
    'POST /instances/handoffs/4': () => (handoffs = [{ ...handoffs[0]!, status: 'sent' }])[0],
    'DELETE /instances/1': () => void (peers = [peer(2)]),
    'DELETE /instances/2': () => void (peers = []),
  });
  renderPanel(<Instances />, language);
  await wait();
  let said = listen(language);
  press(texts.approve);
  await wait();
  expectQuiet(said, texts.delivered('Pebbo'));

  const disconnect = common.actionOn(texts.disconnect, texts.named('Pebbo'));
  for (const next of [common.listGoesOn('Pebbo'), texts.disconnected('Pebbo')]) {
    said = listen(language);
    const [first] = screen.getAllByRole('button', { name: disconnect });
    first!.focus();
    fireEvent.click(first!);
    confirm(texts.disconnect);
    await wait();
    expectQuiet(said, texts.disconnectQuestion('Pebbo'), disconnect, texts.disconnected('Pebbo'), next);
    await wait(6000);
  }
});

test.each(languages)('changing the address and the token of an integration in %s', async (language) => {
  const { common, integrations: texts } = MESSAGES[language];
  // Someone called the integration like Pebbo, and its computer is called like that as well.
  const address = 'http://pebbo.local:8123/api/mcp';
  let integration = {
    id: 1,
    name: 'Pebbo',
    url: address,
    permission: 'household',
    enabled: true,
    allow_public: false,
    home_assistant: false,
    has_token: false,
    public_host: null,
    allowed_host: null,
    status: { state: 'connected', message: '', tools: [], live_context: false, checked_at: 0 },
  };
  mockCore({
    '/integrations': () => [integration],
    'PATCH /integrations/1': ({ body }: Call) => (integration = { ...integration, ...(body as object) }),
  });
  renderPanel(<Integrations />, language);
  await wait();

  const said = listen(language);
  press(common.actionOn(texts.changeAddress, 'Pebbo'));
  await wait();
  // The page puts the focus into the field. A screen reader says its name and what is in it.
  const field = document.activeElement as HTMLInputElement;
  expect(field.value).toBe(address);
  const spoken = said.findIndex((text) => text.endsWith(address));
  expect(said[spoken]).toBe(`${field.getAttribute('aria-label')}, ${address}`);
  expect(field.getAttribute('aria-label')).not.toContain('Pebbo');

  fireEvent.change(field, { target: { value: `${address}/assist` } });
  fireEvent.submit(field.closest('form')!);
  await wait();
  expect(said.some((text) => text.includes(common.saved))).toBe(true);
  // From the field on, nothing that is said wakes Pebbo, alone or with what follows.
  expect(joined(said.slice(spoken)).filter(wakesPebbo)).toEqual([]);

  // The field for a new token gets the focus the same way. It is empty, so only its name is said.
  await wait(6000); // The notice about the address is gone.
  const heard = listen(language);
  press(common.actionOn(texts.changeToken, 'Pebbo'));
  await wait();
  const token = document.activeElement as HTMLInputElement;
  expect(token.type).toBe('password');
  const name = token.getAttribute('aria-label')!;
  expect(name).not.toContain('Pebbo');
  const named = heard.indexOf(name);
  expect(named).toBeGreaterThan(-1);
  fireEvent.change(token, { target: { value: 'synthetic-token' } });
  fireEvent.submit(token.closest('form')!);
  await wait();
  expect(heard.slice(named).some((text) => text.includes(common.saved))).toBe(true);
  expect(heard.join(' ')).not.toContain('synthetic-token');
  expect(joined(heard.slice(named)).filter(wakesPebbo)).toEqual([]);
});
