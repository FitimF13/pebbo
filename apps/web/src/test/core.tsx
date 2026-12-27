import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { expect, vi } from 'vitest';
import { Shell } from '../control/shell';
import { setLanguage, type Language } from '../i18n';
import { SpokenLanguage } from '../spoken';
import { NetworkBlockedError } from './network-guard';

export interface Call {
  url: string;
  method: string;
  body?: unknown;
}

type Answer = unknown | ((call: Call) => unknown);

export const refuse = (status: number, detail?: string) => () =>
  new Response(detail === undefined ? 'no JSON' : JSON.stringify({ detail }), { status });

export const unreachable = () => {
  throw new TypeError('Failed to fetch');
};

/**
 * A core made of answers, by "METHOD /path" below /api/control or by path for reading.
 * Unknown lists are empty and unknown changes succeed. The household is in the browser's time zone. Everything but the core is blocked. A voice
 * from `mockVoice` keeps working when it was there before.
 */
export function mockCore(given: Record<string, Answer> = {}) {
  const answers: Record<string, Answer> = {
    '/calendar/zone': { time_zone: new Intl.DateTimeFormat().resolvedOptions().timeZone },
    ...given,
  };
  const calls: Call[] = [];
  const voice = vi.isMockFunction(globalThis.fetch) ? globalThis.fetch : undefined;
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/offer' && voice) return voice(url, init);
      if (url === '/health') {
        const health = answers['/health'] ?? { status: 'ok', version: '0' };
        return typeof health === 'function' ? (health as () => Response)() : Response.json(health);
      }
      if (!url.startsWith('/api/control/')) throw new NetworkBlockedError(url);
      const call: Call = { url: url.slice('/api/control'.length), method: init?.method ?? 'GET' };
      if (init?.body) call.body = JSON.parse(String(init.body));
      calls.push(call);
      const reading = call.method === 'GET';
      const answer = answers[`${call.method} ${call.url}`] ?? (reading ? answers[call.url] : undefined);
      // An answer can be a promise, to decide when it arrives.
      const result = await (typeof answer === 'function' ? (answer as (call: Call) => unknown)(call) : answer);
      if (result instanceof Response) return result;
      if (result === undefined && !reading) return new Response(null, { status: 204 });
      return Response.json(result ?? []);
    }),
  );
  return {
    calls,
    /** Change an entry to let the core answer differently from now on. */
    answers,
    /** Waits until the core got this change. */
    received: (method: string, url: string, body?: unknown) =>
      waitFor(() => expect(calls).toContainEqual(body === undefined ? { url, method } : { url, method, body })),
  };
}

/** Renders one panel of the control centre in a language, with a core that speaks German or the one given. */
export function renderPanel(panel: ReactNode, language: Language = 'de', spoken: Language | null = 'de') {
  setLanguage(language);
  return render(
    <SpokenLanguage value={spoken ?? undefined}>
      <Shell>{panel}</Shell>
    </SpokenLanguage>,
  );
}

export const button = (name: string | RegExp) => screen.getByRole('button', { name }) as HTMLButtonElement;

/** Answers the open question with the word on its button. */
export const confirm = (action: string) =>
  fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: action }));

/** Clicks a button, as a keyboard does with the focus on it, and confirms the question that follows. */
export function clickAndConfirm(name: string) {
  press(name);
  confirm(name.split(':')[0]!);
}

/** Uses a button the way a keyboard does: the focus is on it. */
export function press(name: string | RegExp) {
  const target = button(name);
  target.focus();
  fireEvent.click(target);
}
