// @vitest-environment jsdom
/** A person's own voice in the settings: seen, agreed to, paused and deleted. Only the core's answer counts. */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { answerDialog, announced, button, dialog, FakePebbo, openTab, setInBackground, settle, startApp } from './test/phone';
import { createClient } from './api/client';
import { createDemoClient } from './demo/client';
import { de } from './i18n/de';
import { en } from './i18n/en';

const texts = de.voice;
const agreed = { status: 'on', samples: 6, agreed_at: 1_766_000_000, agreed_via: 'conversation' } as const;
const offered = () =>
  [texts.agree, texts.pause, texts.resume, texts.withdraw, texts.remove].filter((name) => screen.queryByRole('button', { name }));

async function openSettings(pebbo = new FakePebbo(), language: 'de' | 'en' = 'de') {
  const app = await startApp({ pebbo, language });
  openTab(language === 'de' ? 'Einstellungen' : 'Settings');
  await screen.findByText(language === 'de' ? texts.title : en.voice.title);
  await settle();
  return app;
}

describe('my own voice', () => {
  test('nothing is recognised until I agree, and I read before what I agree to', async () => {
    const { pebbo } = await openSettings();
    expect(screen.getByText(texts.states.off)).toBeDefined();
    expect(screen.getByText(texts.terms).textContent).toContain('Eine Aufnahme wird nie gespeichert');
    expect(offered()).toEqual([texts.agree]);
    expect(pebbo.voice.decided).toEqual([]);

    fireEvent.click(button(texts.agree));
    expect(await screen.findByText(texts.states.on)).toBeDefined();
    expect(pebbo.voice.decided).toEqual(['agree']);
    expect(screen.getByText(/^Zugestimmt: .*, am Handy$/)).toBeDefined();
    // Agreeing alone teaches Pebbo no voice.
    expect(screen.getByText(/^Pebbo kennt deine Stimme noch nicht\. Sag «Hey Pebbo, ich bin Sara und du darfst dir meine Stimme merken»/)).toBeDefined();
    expect(offered()).toEqual([texts.pause, texts.withdraw]);
    expect(announced).toContain(texts.saved.agree);
  });

  test('pausing keeps the voice, and resuming goes on with it', async () => {
    const pebbo = new FakePebbo();
    pebbo.voice.set(agreed);
    await openSettings(pebbo);
    expect(screen.getByText(/^Zugestimmt: .*, im Gespräch$/)).toBeDefined();
    fireEvent.click(button(texts.pause));
    expect(await screen.findByText(texts.states.paused)).toBeDefined();
    expect(offered()).toEqual([texts.resume, texts.withdraw]);
    fireEvent.click(button(texts.resume));
    expect(await screen.findByText(texts.states.on)).toBeDefined();
    expect(pebbo.voice.decided).toEqual(['pause', 'resume']);
    expect(pebbo.voice.view?.samples).toBe(6);
  });

  test('taking it back asks first, and says that the voice is deleted', async () => {
    const pebbo = new FakePebbo();
    pebbo.voice.set(agreed);
    await openSettings(pebbo);
    fireEvent.click(button(texts.withdraw));
    expect([dialog.title, dialog.text]).toEqual([texts.withdrawTitle, texts.withdrawText]);
    await answerDialog(de.common.cancel);
    expect(pebbo.voice.decided).toEqual([]);

    fireEvent.click(button(texts.withdraw));
    await answerDialog(texts.confirm);
    expect(await screen.findByText(texts.states.off)).toBeDefined();
    expect(pebbo.voice.decided).toEqual(['withdraw']);
    expect(offered()).toEqual([texts.agree]);
    expect(announced).toContain(texts.saved.withdraw);
  });

  test('a voice from before an update is not used until I decide, and can be deleted without agreeing', async () => {
    const pebbo = new FakePebbo();
    pebbo.voice.set({ status: 'ask', samples: 6 });
    await openSettings(pebbo);
    expect(screen.getByText(texts.states.ask)).toBeDefined();
    expect(offered()).toEqual([texts.agree, texts.remove]);
    fireEvent.click(button(texts.remove));
    await answerDialog(texts.confirm);
    expect(await screen.findByText(texts.states.off)).toBeDefined();
    expect(pebbo.voice.decided).toEqual(['withdraw']);
  });

  test('a child cannot agree, but can delete a voice that is still stored', async () => {
    const pebbo = new FakePebbo();
    pebbo.voice.set({ status: 'ask', samples: 3, can_agree: false });
    await openSettings(pebbo);
    expect(screen.getByText(`${texts.child} ${texts.childStored}`)).toBeDefined();
    expect(offered()).toEqual([texts.remove]);
    fireEvent.click(button(texts.remove));
    await answerDialog(texts.confirm);
    expect(await screen.findByText(texts.child)).toBeDefined();
    expect(offered()).toEqual([]);
  });

  test('an app that does not know what the core asks for lets nobody agree to it', async () => {
    const pebbo = new FakePebbo();
    pebbo.voice.set({ asks_for: 'voice-2' });
    await openSettings(pebbo);
    expect(screen.getByText(texts.otherTerms)).toBeDefined();
    expect(screen.queryByText(texts.terms)).toBeNull();
    expect(offered()).toEqual([]);
  });

  test('when the core asks for something else in between, nothing counts as agreed', async () => {
    const { pebbo } = await openSettings();
    pebbo.voice.set({ asks_for: 'voice-2' });
    fireEvent.click(button(texts.agree));
    expect(await screen.findByText(de.errors.failed)).toBeDefined();
    expect(screen.getByText(texts.states.off)).toBeDefined();
    expect(screen.getByText(texts.otherTerms)).toBeDefined();
    expect(announced).not.toContain(texts.saved.agree);
  });

  test.each([
    ['never arrived', 'lost', texts.states.on],
    ['was stored, but its answer was lost', 'unanswered', texts.states.paused],
  ] as const)('a change that %s shows what the core has', async (_, change, state) => {
    const pebbo = new FakePebbo();
    pebbo.voice.set(agreed).change = change;
    await openSettings(pebbo);
    fireEvent.click(button(texts.pause));
    expect(await screen.findByText(de.errors.offline)).toBeDefined();
    expect(screen.getByText(state)).toBeDefined();
    expect(announced).not.toContain(texts.saved.pause);
    // It can be tried again, and the error goes with it.
    pebbo.voice.change = 'answered';
    fireEvent.click(button(texts.reload));
    await waitFor(() => expect(screen.queryByText(de.errors.offline)).toBeNull());
  });

  test('coming back to the app shows what changed elsewhere', async () => {
    const pebbo = new FakePebbo();
    pebbo.voice.set(agreed);
    await openSettings(pebbo);
    // The owner switched it off in the control centre.
    pebbo.voice.set({ status: 'off', samples: 0, agreed_at: null, agreed_via: null });
    setInBackground(true);
    setInBackground(false);
    expect(await screen.findByText(texts.states.off)).toBeDefined();
    expect(offered()).toEqual([texts.agree]);
  });

  test('a core from before this says that it has to be updated', async () => {
    const pebbo = new FakePebbo();
    pebbo.voice.view = undefined;
    await openSettings(pebbo);
    expect(screen.getByText(de.errors.outdated)).toBeDefined();
    expect(offered()).toEqual([]);
  });

  test('speaks English too', async () => {
    const { pebbo } = await openSettings(new FakePebbo(), 'en');
    expect(screen.getByText(en.voice.terms)).toBeDefined();
    fireEvent.click(button('Agree'));
    expect(await screen.findByText(en.voice.states.on)).toBeDefined();
    fireEvent.click(button('Take back and delete voice'));
    await answerDialog('Delete');
    expect(await screen.findByText(en.voice.states.off)).toBeDefined();
    expect(pebbo.voice.decided).toEqual(['agree', 'withdraw']);
  });
});

test('the client sends each decision once, to its own route, with the token of this phone', async () => {
  const sent: [string, string, unknown, string | null][] = [];
  const client = createClient({
    address: 'http://192.168.1.20:8100',
    token: 'tok',
    fetch: async (url, init) => {
      sent.push([init?.method ?? '', url, init?.body ?? null, new Headers(init?.headers).get('Authorization')]);
      return Response.json({});
    },
  });
  for (const ask of [client.voice, client.agreeToVoice, client.pauseVoice, client.resumeVoice, client.withdrawVoice]) await ask();
  const route = 'http://192.168.1.20:8100/api/app/voice';
  expect(sent).toEqual([
    ['GET', route, null, 'Bearer tok'],
    ['POST', `${route}/agree`, '{"agreed_to":"voice-1"}', 'Bearer tok'],
    ['POST', `${route}/pause`, null, 'Bearer tok'],
    ['POST', `${route}/resume`, null, 'Bearer tok'],
    ['DELETE', route, null, 'Bearer tok'],
  ]);
});

test('the demo shows every state without a voice', async () => {
  const demo = createDemoClient(() => de);
  const states = [await demo.voice(), await demo.agreeToVoice(), await demo.pauseVoice(), await demo.resumeVoice(), await demo.withdrawVoice()];
  expect(states.map(({ status, samples }) => [status, samples])).toEqual([['off', 0], ['on', 0], ['paused', 0], ['on', 0], ['off', 0]]);
  expect((await demo.voice()).agreed_at).toBeNull();
});
