// @vitest-environment jsdom
/** A message whose answer got lost, sent again (decision 200). */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { expect, test } from 'vitest';
import { announced, button, FakePebbo, openTab, setPhoneLanguage, startApp, type } from './test/phone';
import { de } from './i18n/de';
import { en } from './i18n/en';

const TEXT = 'Mach das Licht an';
const answer = { answer: 'Mach ich.', emotion: 'happy', actions: [] };
const lost = (): never => {
  throw new TypeError('Network request failed');
};

/** A Pebbo that did what was asked, but whose answer never arrived. */
async function withLostAnswer(chatOnce = true) {
  const pebbo = new FakePebbo();
  pebbo.chatOnce = chatOnce;
  pebbo.chat = lost;
  await startApp({ pebbo });
  type(de.chat.placeholder, TEXT);
  fireEvent.click(button(de.chat.send));
  await screen.findByRole('button', { name: de.chat.resend });
  return pebbo;
}

test('it keeps its id, also after a look at another tab', async () => {
  const pebbo = await withLostAnswer();
  openTab(de.tabs.reminders);
  openTab(de.tabs.chat);
  fireEvent.click(button(de.chat.resend));
  await waitFor(() => expect(pebbo.messages).toHaveLength(2));
  pebbo.chat = () => answer;
  fireEvent.click(await screen.findByRole('button', { name: de.chat.resend }));
  expect(await screen.findByText(answer.answer)).toBeDefined();

  const [first, second, third] = pebbo.messages;
  expect(first).toEqual({ text: TEXT, message_id: expect.stringMatching(/^[A-Za-z0-9-]{36}$/) });
  expect(second).toEqual({ ...first, repeated_after: expect.any(Number) });
  expect(third).toEqual({ ...first, repeated_after: expect.any(Number) });
  expect(screen.getAllByText(TEXT)).toHaveLength(1);
});

test('the same words written again are a new message', async () => {
  const pebbo = await withLostAnswer();
  pebbo.chat = () => answer;
  type(de.chat.placeholder, TEXT);
  fireEvent.click(button(de.chat.send));
  await screen.findByText(answer.answer);
  const [first, second] = pebbo.messages;
  expect(second).toEqual({ text: TEXT, message_id: expect.any(String) });
  expect(second?.message_id).not.toBe(first?.message_id);
});

test('if Pebbo cannot tell what became of it, the app says so and offers to write it again', async () => {
  const pebbo = await withLostAnswer();
  pebbo.chat = () => Response.json({ detail: 'Unklar.' }, { status: 409 });
  fireEvent.click(button(de.chat.resend));
  expect(await screen.findByText(de.errors.unclear)).toBeDefined();
  expect(announced).toContain(de.errors.unclear);
  expect(screen.queryByRole('button', { name: de.chat.resend })).toBeNull();
  setPhoneLanguage('en-GB');
  expect(screen.getByText(en.errors.unclear)).toBeDefined();

  pebbo.chat = () => answer;
  const sent = pebbo.messages.length;
  fireEvent.click(button(en.chat.rewrite));
  expect(screen.getByLabelText<HTMLTextAreaElement>(en.chat.placeholder).value).toBe(TEXT);
  expect(pebbo.messages).toHaveLength(sent);
  fireEvent.click(button(en.chat.send));
  await screen.findByText(answer.answer);
  expect(pebbo.messages.at(-1)).toEqual({ text: TEXT, message_id: expect.any(String) });
  expect(pebbo.messages.at(-1)?.message_id).not.toBe(pebbo.messages[0]?.message_id);
});

test('an older Pebbo does not get a message again that it may have carried out', async () => {
  const pebbo = await withLostAnswer(false);
  pebbo.chat = () => answer;
  fireEvent.click(button(de.chat.resend));
  expect(await screen.findByText(de.errors.unclear)).toBeDefined();
  expect(button(de.chat.rewrite)).toBeDefined();
  expect(pebbo.messages).toHaveLength(1);
});

test('an older Pebbo gets a message again that it certainly did not carry out', async () => {
  const pebbo = new FakePebbo();
  pebbo.chatOnce = false;
  pebbo.chat = () => Response.json({ detail: 'Kein Modell.' }, { status: 503 });
  await startApp({ pebbo });
  type(de.chat.placeholder, TEXT);
  fireEvent.click(button(de.chat.send));
  const again = await screen.findByRole('button', { name: de.chat.resend });
  pebbo.chat = () => answer;
  fireEvent.click(again);
  expect(await screen.findByText(answer.answer)).toBeDefined();
  expect(pebbo.messages[1]).toEqual(pebbo.messages[0]);
});

test('without a connection the message stays, and can be sent once there is one', async () => {
  const pebbo = await withLostAnswer();
  pebbo.offline = true;
  fireEvent.click(button(de.chat.resend));
  await waitFor(() => expect(screen.queryByText(de.chat.thinking)).toBeNull());
  expect(await screen.findByRole('button', { name: de.chat.resend })).toBeDefined();
  expect(pebbo.messages).toHaveLength(1);
  pebbo.offline = false;
  pebbo.chat = () => answer;
  fireEvent.click(button(de.chat.resend));
  expect(await screen.findByText(answer.answer)).toBeDefined();
});
