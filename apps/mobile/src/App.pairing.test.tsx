// @vitest-environment jsdom
/** Pairing that breaks off: whether this phone is paired must be clear, and nothing half done may stay. */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { announced, answerDialog, button, FakePebbo, openUrl, QR, settle, startApp, type } from './test/phone';
import { de } from './i18n/de';
import { en } from './i18n/en';

type Fails = 'lost' | 'refused' | undefined;

/** A Pebbo whose answer to one request gets lost, or that refuses the phone. */
class UnsteadyPebbo extends FakePebbo {
  fails: Record<string, Fails> = {};

  constructor() {
    super();
    const answer = this.fetch;
    this.fetch = async (url, init) => {
      const reply = await answer(url, init);
      const fails = this.fails[this.calls.at(-1) ?? ''];
      if (fails === 'lost') throw new TypeError('Network request failed');
      return fails === 'refused' ? Response.json({ detail: 'x' }, { status: 401 }) : reply;
    };
  }
}

async function attempt(pebbo: FakePebbo, language: 'de' | 'en' = 'de') {
  const started = await startApp({ paired: false, pebbo, language });
  openUrl(QR);
  announced.length = 0;
  fireEvent.click(button(language === 'de' ? 'Koppeln' : 'Pair'));
  return started;
}

const alertText = async () => (await screen.findByRole('alert')).textContent;

describe.each([
  ['de', de],
  ['en', en],
] as const)('in the language %s', (language, texts) => {
  test('a lost answer to the code means not paired', async () => {
    const pebbo = new UnsteadyPebbo();
    pebbo.fails['POST /pair'] = 'lost';
    const { services } = await attempt(pebbo, language);
    expect(await alertText()).toBe(texts.errors.pairingLost);
    expect(announced).toEqual([texts.errors.pairingLost]);
    expect(services.credentials.value).toBeNull();
    // Nothing is tried again without a tap.
    await settle();
    expect(pebbo.calls).toEqual(['POST /pair']);
  });

  test('a lost confirmation can be asked for again, without using the code twice', async () => {
    const pebbo = new UnsteadyPebbo();
    pebbo.fails['GET /me'] = 'lost';
    const { services } = await attempt(pebbo, language);
    expect(await alertText()).toBe(texts.errors.pairingUnconfirmed);
    // Kept, so that closing the app now loses nothing.
    expect(services.credentials.value).toContain('"token":"tok"');

    pebbo.fails = {};
    fireEvent.click(button(texts.pairing.check));
    await waitFor(() => expect(announced.at(-1)).toBe(texts.pairing.done('Sara')));
    expect(pebbo.calls.filter((call) => call === 'POST /pair')).toHaveLength(1);
  });

  test('a pairing Pebbo has dropped meanwhile is over on the phone too', async () => {
    const pebbo = new UnsteadyPebbo();
    pebbo.fails['GET /me'] = 'lost';
    const { services } = await attempt(pebbo, language);
    await alertText();
    pebbo.fails['GET /me'] = 'refused';
    fireEvent.click(button(texts.pairing.check));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe(texts.errors.pairingEnded));
    expect(services.credentials.value).toBeNull();
    expect(button(texts.pairing.submit)).toBeDefined();
  });
});

/**
 * A Pebbo whose codes run out by its own clock, as `test_a_code_that_runs_out_while_the_phone_has_no_connection_is_over`
 * in core/tests/test_phone_invitations.py holds the core to. It gives no reason, so nobody can probe for codes.
 */
class TimedPebbo extends FakePebbo {
  code: string | undefined = '042817';

  constructor() {
    super();
    const answer = this.fetch;
    this.fetch = async (url, init) => {
      if (this.offline || !url.endsWith('/pair')) return answer(url, init);
      const sent = JSON.parse(String(init?.body)) as { code: string };
      const known = { ...init, body: JSON.stringify({ ...sent, code: sent.code === this.code ? '042817' : '000000' }) };
      return answer(url, known);
    };
  }
}

describe.each([
  ['a day behind', -86_400_000],
  ['a day ahead', 86_400_000],
])('on a phone whose clock is %s', (_, off) => {
  test.each([
    ['de', de],
    ['en', en],
  ] as const)('a code that ran out while the connection was gone needs a new one (%s)', async (language, texts) => {
    const now = Date.now;
    vi.spyOn(Date, 'now').mockImplementation(() => now() + off);
    const pebbo = new TimedPebbo();
    pebbo.offline = true;
    const { services } = await attempt(pebbo, language);
    expect(await alertText()).toBe(texts.errors.pairingLost);

    // The connection is back, but by the clock of the core the code is over.
    pebbo.offline = false;
    pebbo.code = undefined;
    fireEvent.click(button(texts.pairing.submit));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe(texts.errors.code));
    expect(services.credentials.value).toBeNull();
    // Two taps, two questions: the app neither repeats a code by itself nor decides that it is over.
    expect(pebbo.calls).toEqual(['POST /pair', 'POST /pair']);

    pebbo.code = '310754';
    type('Code', '310754');
    fireEvent.click(button(texts.pairing.submit));
    await waitFor(() => expect(announced.at(-1)).toBe(texts.pairing.done('Sara')));
    expect(services.credentials.value).toContain('"token":"tok"');
  });
});

test('the demo waits until a typed code has an outcome', async () => {
  const pebbo = new UnsteadyPebbo();
  pebbo.fails['GET /me'] = 'lost';
  await startApp({ paired: false, pebbo });
  type('Adresse von Pebbo', '192.168.1.20');
  type('Code', '042817');
  fireEvent.click(button('Koppeln'));
  await alertText();
  expect(button(de.demo.start).getAttribute('aria-disabled')).toBe('true');
  expect(button(de.pairing.check)).toBeDefined();
});

test('another code gives up the unconfirmed pairing first', async () => {
  const pebbo = new UnsteadyPebbo();
  pebbo.fails['GET /me'] = 'lost';
  const { services } = await attempt(pebbo);
  await alertText();
  type('Code', '111111');
  fireEvent.click(button('Koppeln'));
  await waitFor(() => expect(screen.getByRole('alert').textContent).toBe(de.errors.code));
  expect(pebbo.calls).toEqual(['POST /pair', 'GET /me', 'DELETE /me', 'POST /pair']);
  expect(services.credentials.value).toBeNull();
});

test('an app closed before the confirmation says at the next start if Pebbo does not know it', async () => {
  const pebbo = new UnsteadyPebbo();
  pebbo.fails['GET /me'] = 'lost';
  const { services, view } = await attempt(pebbo);
  await alertText();
  view.unmount();
  pebbo.fails = Object.fromEntries(['me', 'notifications', 'reminders', 'memories'].map((path) => [`GET /${path}`, 'refused']));
  await startApp({ pebbo, credentials: services.credentials });
  expect(await alertText()).toBe(de.refused.text);
  fireEvent.click(button(de.refused.remove));
  await answerDialog(de.refused.remove);
  await waitFor(() => expect(services.credentials.value).toBeNull());
});
