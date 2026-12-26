// @vitest-environment jsdom
/** The approvals tab: what someone sees before they decide, and that a decision counts once, for that request. */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import {
  announced,
  answerDialog,
  approval,
  button,
  CREDENTIALS,
  dialog,
  FakePebbo,
  later,
  memoryStore,
  openTab,
  openUrl,
  QR,
  setInBackground,
  setPhoneLanguage,
  settle,
  startApp,
  tapOnceFree,
  vibrations,
} from './test/phone';
import type { AppApproval } from '@pebbo/contracts';
import { de } from './i18n/de';
import { en } from './i18n/en';
import { POLL_MS } from './polling';

const OPEN = 'Haustür aufschliessen';
const APPROVE = `Freigeben: ${OPEN}`;
const SARA = { id: 2, name: 'Sara' };
const LAMP = { targets: [{ name: 'Tor', domain: 'cover', area: 'Hof', kind: 'gate' }], arguments: { name: 'Tor' } };

afterEach(() => vi.useRealTimers());

async function openApprovals(...list: AppApproval[]) {
  const pebbo = new FakePebbo();
  pebbo.approvals = list;
  const app = await startApp({ pebbo });
  openTab('Freigaben');
  if (list.length > 0) await screen.findAllByText(OPEN);
  return app;
}

/** The app asks again, as it does every few seconds. */
async function askAgain() {
  setInBackground(true);
  setInBackground(false);
  await settle();
}

const result = async () => (await screen.findByRole('alert')).textContent;

describe('what is shown', () => {
  test('the exact action, its target, who asked, until when and why', async () => {
    await openApprovals(approval(7));
    for (const text of ['aufschliessen: Haustür (Flur)', 'Gefragt hat: Jonas', 'Gefragt über: Stimme', 'name: Haustür']) {
      expect(screen.getByLabelText(text)).toBeDefined();
    }
    expect(screen.getByLabelText('Werkzeug: zuhause_HassTurnOff')).toBeDefined();
    expect(screen.getByLabelText(/^Gültig bis: .*\d\d:\d\d$/)).toBeDefined();
    expect(screen.getByText(de.approvals.reasons.guarded)).toBeDefined();
    expect(screen.getByRole('tab', { name: /Freigaben/ }).textContent).toBe('1Freigaben');
  });

  test('keeps the order of the core and counts what this person can approve', async () => {
    const own = { requester: SARA, actor: SARA, approver: { id: 9, name: 'Tom' }, can_approve: false };
    await openApprovals(
      approval(4, LAMP),
      approval(900, own),
      approval(8),
      approval(2, { status: 'expired' }),
      approval(77, { status: 'denied' }),
    );
    const titles = screen.getAllByRole('heading').map((heading) => heading.textContent);
    expect(titles.filter((title) => title === OPEN || title === 'Tor schliessen')).toEqual(['Tor schliessen', OPEN, OPEN]);
    expect(screen.getByRole('tab', { name: /Freigaben/ }).textContent).toBe('2Freigaben');
    const [expired, denied] = [screen.getByText(/^Abgelaufen/), screen.getByText(/^Abgelehnt/)];
    expect(expired.compareDocumentPosition(denied)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });

  test('offers only what the core allows, and says who decides', async () => {
    const { pebbo } = await openApprovals(
      approval(5, { requester: SARA, actor: SARA, approver: { id: 9, name: 'Tom' }, can_approve: false }),
    );
    expect(screen.queryByRole('button', { name: /^Freigeben/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /^Ablehnen/ })).toBeNull();
    expect(screen.getByLabelText('Entscheiden muss: Tom')).toBeDefined();
    await tapOnceFree(`Zurückziehen: ${OPEN}`);
    expect(dialog.title).toBe('Anfrage zurückziehen?');
    await answerDialog('Zurückziehen');
    expect(await result()).toBe(`${OPEN}. Zurückgezogen. Es ist nichts passiert.`);
    expect(pebbo.decided).toEqual([[5, false]]);
  });

  test('does not show what someone else told Pebbo, and says so', async () => {
    const pebbo = new FakePebbo();
    pebbo.approvals = [approval(5, { tool: 'remember', source: 'pebbo', arguments: null, targets: [], reason: 'rule' })];
    await startApp({ pebbo });
    openTab('Freigaben');
    expect(await screen.findByText(de.approvals.hidden)).toBeDefined();
    expect(screen.getByText('«remember» ausführen')).toBeDefined();
  });

  test('says when nothing waits, in both languages', async () => {
    await openApprovals();
    expect(await screen.findByText(de.approvals.emptyTitle)).toBeDefined();
    setPhoneLanguage('en-GB');
    expect(screen.getByText(en.approvals.emptyTitle)).toBeDefined();
  });

  test('a request that arrives is said once, one that was there already is the number on the tab', async () => {
    const { pebbo } = await openApprovals(approval(7));
    expect(announced).toEqual([]);
    pebbo.approvals = [approval(3, LAMP), approval(7)];
    await askAgain();
    await askAgain();
    expect(announced).toEqual(['Eine Freigabe wartet auf dich: Tor schliessen']);
    expect(vibrations).toEqual(['warning']);
  });
});

describe('deciding', () => {
  test('needs a second, deliberate yes that names the request', async () => {
    const { pebbo } = await openApprovals(approval(7));
    await tapOnceFree(APPROVE);
    expect(dialog.title).toBe('Wirklich freigeben?');
    expect(dialog.text).toBe(`${OPEN}\naufschliessen: Haustür (Flur)\nGefragt hat: Jonas`);
    await answerDialog('Abbrechen');
    expect(pebbo.decided).toEqual([]);

    await tapOnceFree(APPROVE);
    await answerDialog('Freigeben');
    expect(await result()).toBe(`${OPEN}. Freigegeben und ausgeführt.`);
    expect(announced).toEqual([`${OPEN}. Freigegeben und ausgeführt.`]);
    expect(pebbo.decided).toEqual([[7, true]]);
    expect(screen.queryByRole('button', { name: APPROVE })).toBeNull();
    expect(screen.getByRole('tab', { name: /Freigaben/ }).textContent).toBe('Freigaben');
    fireEvent.click(button('OK'));
    expect(screen.queryByRole('alert')).toBeNull();
  });

  test.each([
    ['no overview', de.approvals.reasons.overview],
    ['unknown tool', de.approvals.reasons.unknown],
  ])('the question says that nobody can tell what it does (%s)', async (reason, text) => {
    const pebbo = new FakePebbo();
    pebbo.approvals = [approval(7, { targets: [], reason })];
    await startApp({ pebbo });
    openTab('Freigaben');
    await tapOnceFree('Freigeben: «zuhause_HassTurnOff» ausführen');
    expect(dialog.text.split('\n').at(-1)).toBe(text);
  });

  test('a double tap decides once', async () => {
    const { pebbo } = await openApprovals(approval(7), approval(8, LAMP));
    await tapOnceFree(APPROVE);
    const yes = dialog.buttons.find(({ text }) => text === 'Freigeben');
    fireEvent.click(button(APPROVE));
    await answerDialog('Freigeben');
    await act(async () => yes?.onPress?.());
    await settle();
    expect(pebbo.decided).toEqual([[7, true]]);
    expect(await result()).toBe(`${OPEN}. Freigegeben und ausgeführt.`);
  });

  test('a tap right after the list has moved reaches nothing', async () => {
    const { pebbo } = await openApprovals(approval(7));
    await waitFor(() => expect(button(APPROVE).getAttribute('aria-disabled')).not.toBe('true'));
    pebbo.approvals = [approval(8, LAMP), approval(7)];
    await askAgain();
    for (const name of [APPROVE, 'Freigeben: Tor schliessen']) fireEvent.click(button(name));
    expect(dialog.title).toBe('');
    await tapOnceFree(APPROVE);
    expect(dialog.text).toMatch(/^Haustür/);
  });

  test('a yes to a request that a newer one replaced meanwhile counts for neither', async () => {
    const { pebbo } = await openApprovals(approval(7));
    await tapOnceFree(APPROVE);
    pebbo.approvals = [approval(8), approval(7, { status: 'invalid', outcome: 'restart' })];
    await askAgain();
    await answerDialog('Freigeben');
    expect(pebbo.decided).toEqual([]);
    expect(await result()).toBe(`${OPEN}. ${de.approvals.refused.closed}`);
    expect(screen.getByText(de.approvals.invalid.restart)).toBeDefined();
  });

  test.each([
    ['handled by someone else', 409, 'closed'],
    ['no longer there, or its approver was unpaired', 404, 'missing'],
    ['not theirs any more', 403, 'forbidden'],
    ['a number the core cannot read', 422, 'rejected'],
  ] as const)('says when the request is %s', async (_, status, reason) => {
    const { pebbo } = await openApprovals(approval(7));
    pebbo.decision = () => {
      if (status === 404) pebbo.approvals = [];
      return Response.json({ detail: 'Eine Meldung vom Core.' }, { status });
    };
    await tapOnceFree(APPROVE);
    await answerDialog('Freigeben');
    expect(await result()).toBe(`${OPEN}. ${de.approvals.refused[reason]}`);
    // The core also answers 404 if one of the people was removed while the call ran.
    expect(/nichts ausgelöst/.test(de.approvals.refused[reason])).toBe(status !== 404);
    expect(pebbo.decided).toHaveLength(1);
  });

  test.each([
    ['', de.approvals.invalid.other],
    ['approver', de.approvals.invalid.approver],
    ['changed', de.approvals.invalid.changed],
    ['expired', de.approvals.invalid.expired],
    ['routine', de.approvals.invalid.routine],
    ['voice', de.approvals.invalid.voice],
  ])('says why a yes was invalid (%s)', async (outcome, text) => {
    const { pebbo } = await openApprovals(approval(7));
    const ended = approval(7, { status: 'invalid', outcome });
    pebbo.decision = () => {
      pebbo.approvals = [ended];
      return Response.json(ended);
    };
    await tapOnceFree(APPROVE);
    await answerDialog('Freigeben');
    expect(await result()).toBe(`${OPEN}. ${text}`);
    expect(vibrations).toEqual(['error']);
  });

  test.each([
    ['not_sent', 'notSent'],
    ['rejected', 'rejected'],
    ['unknown', 'failed'],
    [undefined, 'failed'],
  ] as const)('reports the dispatch result %s without repeating the call', async (dispatch, state) => {
    const { pebbo } = await openApprovals(approval(7));
    const ended = approval(7, { status: 'failed', ...(dispatch && { dispatch }) });
    pebbo.decision = () => {
      pebbo.approvals = [ended];
      return Response.json(ended);
    };
    await tapOnceFree(APPROVE);
    await answerDialog('Freigeben');
    expect(await result()).toBe(`${OPEN}. ${de.approvals.states[state]}`);
    setPhoneLanguage('en-GB');
    expect(await result()).toContain(en.approvals.states[state]);
    await askAgain();
    expect(pebbo.decided).toEqual([[7, true]]);
  });

  test('an approver whom Pebbo refuses sees nothing of it any more, and nothing is sent again', async () => {
    const { pebbo } = await openApprovals(approval(7));
    pebbo.decision = () => Response.json({}, { status: 401 });
    await tapOnceFree(APPROVE);
    await answerDialog('Freigeben');
    expect(await screen.findByText(de.refused.text)).toBeDefined();
    expect(screen.queryByText(/Haustür/)).toBeNull();
    expect(pebbo.decided).toHaveLength(1);
    expect(announced).toEqual([de.refused.text]);
  });
});

describe('an answer that is lost', () => {
  test.each([
    ['the connection breaks', () => Promise.reject(new TypeError('Network request failed'))],
    ['the core fails', () => new Response('Internal Server Error', { status: 500 })],
    ['something else answers', () => new Response('<html></html>')],
  ])('is not taken for a yes or a no when %s', async (_, decision) => {
    const { pebbo } = await openApprovals(approval(7));
    pebbo.decision = decision;
    const questions = () => pebbo.calls.filter((call) => call === 'GET /approvals').length;
    await tapOnceFree(APPROVE);
    const before = questions();
    await answerDialog('Freigeben');
    // It asks for the state instead of sending the decision again.
    await waitFor(() => expect(questions()).toBe(before + 1));
    await askAgain();
    expect(pebbo.decided).toHaveLength(1);
    // The list has answered, so nothing promises an answer any more.
    expect(await result()).toBe(`${OPEN}. ${de.approvals.refused.waiting}`);
    expect(announced).toEqual([`${OPEN}. ${de.approvals.refused.unknown}`, `${OPEN}. ${de.approvals.refused.waiting}`]);
    // The first decision can still take effect.
    pebbo.carryOut(7, true);
    await askAgain();
    expect(await result()).toBe(`${OPEN}. Freigegeben und ausgeführt.`);
  });

  test('is made up for by the next list that knows', async () => {
    const { pebbo } = await openApprovals(approval(7));
    pebbo.decision = () => {
      pebbo.carryOut(7, true);
      pebbo.offline = true;
      return Promise.reject(new TypeError('Network request failed'));
    };
    await tapOnceFree(APPROVE);
    await answerDialog('Freigeben');
    await waitFor(() => expect(screen.getAllByRole('alert')).toHaveLength(2));
    expect(screen.getAllByRole('alert')[0]?.textContent).toBe(`${OPEN}. ${de.approvals.refused.unknown}`);
    pebbo.offline = false;
    await askAgain();
    expect(await result()).toBe(`${OPEN}. Freigegeben und ausgeführt.`);
    expect(announced.filter((text) => text.endsWith('ausgeführt.'))).toHaveLength(1);
    expect(pebbo.decided).toHaveLength(1);
  });

  /** Approve the request, and lose the answer. `arrives`: whether the core got the decision. */
  async function loseAnswer(pebbo: FakePebbo, arrives: boolean) {
    pebbo.decision = () => {
      if (arrives) pebbo.carryOut(7, true);
      return Promise.reject(new TypeError('Network request failed'));
    };
    await tapOnceFree(APPROVE);
    await answerDialog('Freigeben');
    await settle();
    pebbo.decision = undefined;
  }
  /** Longer than the buttons rest after something has moved. */
  const rested = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 900)));
  const taken = (name: string) => button(name).getAttribute('aria-disabled') !== 'true';
  const nothingDenied = () => expect(announced.filter((text) => /nichts ausgelöst/.test(text))).toEqual([]);

  test('takes no second decision until the list shows that the request still waits', async () => {
    const { pebbo } = await openApprovals(approval(7), approval(8, LAMP));
    pebbo.lists = false;
    await loseAnswer(pebbo, false);
    await rested();
    expect([taken(APPROVE), taken(`Ablehnen: ${OPEN}`), taken('Freigeben: Tor schliessen')]).toEqual([false, false, true]);
    expect(screen.getByText(de.approvals.checking)).toBeDefined();
    // Closing the message or a decision about another request frees nothing.
    fireEvent.click(button('OK'));
    await tapOnceFree('Freigeben: Tor schliessen');
    await answerDialog('Freigeben');
    await rested();
    expect(taken(APPROVE)).toBe(false);
    pebbo.lists = true;
    await askAgain();
    expect(screen.queryByText(de.approvals.checking)).toBeNull();
    await tapOnceFree(APPROVE);
    await answerDialog('Freigeben');
    expect(await result()).toBe(`${OPEN}. Freigegeben und ausgeführt.`);
    expect(pebbo.decided.map(([id]) => id)).toEqual([7, 8, 7]);
  });

  test('a late list that frees the request moves the buttons, so they all rest again', async () => {
    const { pebbo } = await openApprovals(approval(7), approval(8, LAMP));
    const gate = later();
    await tapOnceFree(APPROVE);
    pebbo.decision = () => {
      pebbo.gate = gate.promise;
      return Promise.reject(new TypeError('Network request failed'));
    };
    await answerDialog('Freigeben');
    await settle();
    // Without the message only the line on the card moves.
    fireEvent.click(button('OK'));
    await rested();
    const other = 'Freigeben: Tor schliessen';
    expect([taken(APPROVE), taken(other)]).toEqual([false, true]);
    await gate.arrive();
    await settle();
    expect(screen.queryByText(de.approvals.checking)).toBeNull();
    expect([taken(APPROVE), taken(other)]).toEqual([false, false]);
    await rested();
    expect([taken(APPROVE), taken(other)]).toEqual([true, true]);
  });

  test('while the call runs, the card says only that', async () => {
    const { pebbo } = await openApprovals(approval(7));
    pebbo.decision = () => {
      pebbo.approvals = [approval(7, { status: 'executing', can_approve: false, can_deny: false })];
      return Promise.reject(new TypeError('Network request failed'));
    };
    await tapOnceFree(APPROVE);
    await answerDialog('Freigeben');
    expect(await screen.findByText(de.approvals.states.executing)).toBeDefined();
    expect(screen.queryByText(de.approvals.checking)).toBeNull();
    expect(await result()).toBe(`${OPEN}. ${de.approvals.states.executing}`);
  });

  test('follows the request from waiting to running to its end, and says each once', async () => {
    const { pebbo } = await openApprovals(approval(7));
    await loseAnswer(pebbo, false);
    expect(await result()).toBe(`${OPEN}. ${de.approvals.refused.waiting}`);
    pebbo.approvals = [approval(7, { status: 'executing', can_approve: false, can_deny: false })];
    await askAgain();
    await askAgain();
    expect(await result()).toBe(`${OPEN}. ${de.approvals.states.executing}`);
    pebbo.approvals = [approval(7, { status: 'done' })];
    await askAgain();
    await askAgain();
    expect(await result()).toBe(`${OPEN}. ${de.approvals.states.done}`);
    const { refused, states } = de.approvals;
    expect(announced).toEqual([refused.unknown, refused.waiting, states.executing, states.done].map((text) => `${OPEN}. ${text}`));
  });

  test('a refusal after it names what the list says, not that nothing was set off', async () => {
    const { pebbo } = await openApprovals(approval(7));
    // The core still works on the first decision, so its list shows the request as waiting.
    await loseAnswer(pebbo, false);
    await tapOnceFree(APPROVE);
    pebbo.carryOut(7, true);
    await answerDialog('Freigeben');
    await settle();
    expect(pebbo.decided).toHaveLength(2);
    expect(await result()).toBe(`${OPEN}. Freigegeben und ausgeführt.`);
    nothingDenied();
  });

  test.each([
    [409, 'earlier'],
    // One of the people was removed while the second yes ran, so that one may have done it.
    [404, 'missing'],
    [403, 'earlier'],
  ] as const)('a refusal after it (%d) without a list leaves it open', async (status, said) => {
    const { pebbo } = await openApprovals(approval(7));
    await loseAnswer(pebbo, false);
    await tapOnceFree(APPROVE);
    pebbo.lists = false;
    pebbo.decision = () => {
      pebbo.carryOut(7, true);
      return Response.json({}, { status });
    };
    await answerDialog('Freigeben');
    await settle();
    expect(screen.getAllByRole('alert')[0]?.textContent).toBe(`${OPEN}. ${de.approvals.refused[said]}`);
    expect(announced.some((text) => /zweite Antwort zählt nicht/.test(text))).toBe(said === 'earlier');
    await rested();
    expect(taken(APPROVE)).toBe(false);
    pebbo.lists = true;
    await askAgain();
    expect(await result()).toBe(`${OPEN}. Freigegeben und ausgeführt.`);
    nothingDenied();
  });

  test('a question still open when the list tells names what became of the request', async () => {
    const { pebbo } = await openApprovals(approval(7));
    await loseAnswer(pebbo, false);
    await tapOnceFree(APPROVE);
    pebbo.carryOut(7, true);
    await askAgain();
    await answerDialog('Freigeben');
    await settle();
    expect(pebbo.decided).toHaveLength(1);
    expect(await result()).toBe(`${OPEN}. Freigegeben und ausgeführt.`);
    nothingDenied();
  });

  test('a request that is gone afterwards is not said to have done nothing', async () => {
    const { pebbo } = await openApprovals(approval(7));
    pebbo.decision = () => {
      pebbo.approvals = [];
      return Promise.reject(new TypeError('Network request failed'));
    };
    await tapOnceFree(APPROVE);
    await answerDialog('Freigeben');
    await waitFor(async () => expect(await result()).toBe(`${OPEN}. ${de.approvals.refused.missing}`));
    nothingDenied();
  });

  test('a list from before the decision does not bring the request back', async () => {
    const { pebbo } = await openApprovals(approval(7));
    await tapOnceFree(APPROVE);
    const gate = later();
    pebbo.gate = gate.promise;
    const before = pebbo.approvals;
    // The question for the list leaves before the decision and is answered after it.
    setInBackground(true);
    setInBackground(false);
    pebbo.gate = undefined;
    await answerDialog('Freigeben');
    expect(await result()).toBe(`${OPEN}. Freigegeben und ausgeführt.`);
    pebbo.approvals = before;
    await gate.arrive();
    await settle();
    expect(screen.queryByRole('button', { name: APPROVE })).toBeNull();
    expect(pebbo.decided).toHaveLength(1);
  });

  test('a decision that ends while an unpairing fails is shown, not said, and the next one can be made', async () => {
    const pebbo = new FakePebbo();
    pebbo.approvals = [approval(7), approval(8, LAMP)];
    const cleared = later();
    const credentials = {
      ...memoryStore(JSON.stringify(CREDENTIALS)),
      clear: () => cleared.promise.then(() => Promise.reject(new Error('locked'))),
    };
    await startApp({ pebbo, credentials });
    openTab('Freigaben');
    await tapOnceFree(APPROVE);
    const decided = later<Response>();
    pebbo.decision = () => decided.promise;
    await answerDialog('Freigeben');
    openTab('Einstellungen');
    fireEvent.click(button('Entkoppeln'));
    await answerDialog('Entkoppeln');
    await decided.arrive(pebbo.carryOut(7, true));
    await cleared.arrive();
    expect(await screen.findByText(de.errors.failed)).toBeDefined();
    expect(announced).toEqual([de.errors.failed]);
    openTab('Freigaben');
    expect(await result()).toBe(`${OPEN}. Freigegeben und ausgeführt.`);
    // The core knows of the unpairing, so it refuses the next question.
    expect(await screen.findByText(de.refused.text)).toBeDefined();
  });

  test('after unpairing nothing of it is shown or said, and an open question sends nothing', async () => {
    const { pebbo } = await openApprovals(approval(7));
    await tapOnceFree(APPROVE);
    const yes = dialog.buttons.find(({ text }) => text === 'Freigeben');
    openTab('Einstellungen');
    fireEvent.click(button('Entkoppeln'));
    await answerDialog('Entkoppeln');
    await screen.findByText('Hoi! Ich bin Pebbo.');
    pebbo.token = 'new';
    openUrl(QR);
    fireEvent.click(button('Koppeln'));
    await screen.findByText('Hoi Sara!');
    const said = [...announced];
    await act(async () => yes?.onPress?.());
    await settle();
    expect(pebbo.decided).toEqual([]);
    expect(announced).toEqual(said);
  });
});

describe('without the core', () => {
  test('an older core: the tab says to update it, and everything else works', async () => {
    const pebbo = new FakePebbo();
    pebbo.approvals = undefined;
    pebbo.delivery = undefined;
    pebbo.reminders = [{ id: 1, person_id: 2, text: 'Paket', due_at: 4_000_000_000, due_text: '' }];
    await startApp({ pebbo });
    expect(announced).toEqual([]);
    openTab('Freigaben');
    expect(await screen.findByText(de.errors.outdated)).toBeDefined();
    expect(await screen.findByRole('button', { name: 'Nochmals versuchen' })).toBeDefined();
    openTab('Erinnerungen');
    expect(await screen.findByText('Paket')).toBeDefined();
    openTab('Einstellungen');
    expect((await screen.findByRole('alert')).textContent).toBe(de.errors.outdated);
    expect(await screen.findByLabelText('Status: Verbunden')).toBeDefined();
    // The core was updated.
    pebbo.approvals = [approval(7)];
    openTab('Freigaben');
    expect(await screen.findByText(OPEN)).toBeDefined();
  });

  test('offline: the last list stays, marked, and works again afterwards', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { pebbo } = await openApprovals(approval(7));
    pebbo.offline = true;
    await act(() => vi.advanceTimersByTimeAsync(POLL_MS));
    expect(await result()).toBe(`${de.errors.offline} ${de.common.stale}`);
    // Said once, by the question for due reminders.
    expect(announced).toEqual([de.errors.offline]);
    expect(screen.getByText(OPEN)).toBeDefined();
    pebbo.offline = false;
    fireEvent.click(button('Nochmals versuchen'));
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  });
});
