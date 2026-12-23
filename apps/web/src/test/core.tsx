import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { expect, vi } from 'vitest';
import { Shell } from '../control/shell';
import { setLanguage, type Language } from '../i18n';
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
 * Unknown lists are empty and unknown changes succeed. Everything but the core is blocked.
 */
export function mockCore(given: Record<string, Answer> = {}) {
  const answers = { ...given };
  const calls: Call[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      if (!url.startsWith('/api/control/')) throw new NetworkBlockedError(url);
      const call: Call = { url: url.slice('/api/control'.length), method: init?.method ?? 'GET' };
      if (init?.body) call.body = JSON.parse(String(init.body));
      calls.push(call);
      const reading = call.method === 'GET';
      const answer = answers[`${call.method} ${call.url}`] ?? (reading ? answers[call.url] : undefined);
      const result = typeof answer === 'function' ? (answer as (call: Call) => unknown)(call) : answer;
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

/** Renders one panel of the control centre in a language. */
export function renderPanel(panel: ReactNode, language: Language = 'de') {
  setLanguage(language);
  return render(<Shell>{panel}</Shell>);
}

export const button = (name: string | RegExp) => screen.getByRole('button', { name }) as HTMLButtonElement;

/** Clicks a button and answers the question that follows with the same word. */
export function clickAndConfirm(name: string) {
  fireEvent.click(button(name));
  const dialog = screen.getByRole('alertdialog');
  fireEvent.click(within(dialog).getByRole('button', { name: name.split(':')[0]! }));
}
