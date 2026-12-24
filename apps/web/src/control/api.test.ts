import { afterEach, expect, test, vi } from 'vitest';
import { refuse } from '../test/core';

const RESTORED = 'X-Pebbo-Restored';

/** A page that was just loaded, and a core whose mark can change while the page stays open. */
async function page(mark: string | undefined) {
  vi.resetModules();
  const core = { mark, down: false, sent: [] as (string | null)[] };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (_url: string, init?: RequestInit) => {
      core.sent.push(new Headers(init?.headers).get(RESTORED));
      if (core.down) return refuse(503)();
      return Response.json([], { headers: core.mark ? { [RESTORED]: core.mark } : {} });
    }),
  );
  const { request, send } = await import('./api');
  return { core, read: () => request('/people'), change: () => request('/people', send('POST', { name: 'Mia' })) };
}

afterEach(() => vi.unstubAllGlobals());

test('keeps the mark of the first answer, also after another backup was restored', async () => {
  const { core, read, change } = await page('first');
  await read();
  await change();
  core.mark = 'second';
  await read();
  await change();
  expect(core.sent).toEqual([null, 'first', 'first', 'first']);
});

test('a page from before the first restore never takes over a mark', async () => {
  const { core, read, change } = await page(undefined);
  await read();
  core.mark = 'first';
  await read();
  await change();
  expect(core.sent).toEqual([null, null, null]);
});

test('an answer that is an error says nothing about what the page shows', async () => {
  const { core, read, change } = await page('first');
  core.down = true;
  await expect(read()).rejects.toThrow();
  core.down = false;
  await read();
  await change();
  expect(core.sent).toEqual([null, null, 'first']);
});
