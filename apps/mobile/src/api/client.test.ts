import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError, createClient, pair, type Fetch } from './client';

interface Call {
  url: string;
  method: string;
  headers: Record<string, string>;
  body: unknown;
  redirect: RequestRedirect | undefined;
}

function fakeCore(reply: (call: Call) => Response): { fetch: Fetch; calls: Call[] } {
  const calls: Call[] = [];
  const fetch: Fetch = async (url, init) => {
    const call = {
      url,
      method: init?.method ?? 'GET',
      headers: (init?.headers ?? {}) as Record<string, string>,
      body: init?.body ? JSON.parse(String(init.body)) : undefined,
      redirect: init?.redirect,
    };
    calls.push(call);
    return reply(call);
  };
  return { fetch, calls };
}

const ADDRESS = 'http://192.168.1.20:8100';
const clientFor = (fetch: Fetch) => createClient({ address: ADDRESS, token: 't', fetch });
const answering = (reply: () => Response) => clientFor(fakeCore(reply).fetch);

afterEach(() => vi.useRealTimers());

describe('createClient', () => {
  test('sends the token with every request to the paired Pebbo only', async () => {
    const core = fakeCore((call) =>
      call.url.endsWith('/chat')
        ? Response.json({ answer: 'Gern!', emotion: 'happy', actions: ['Hab ich mir gemerkt: Mag Tee.'] })
        : call.method === 'DELETE' || call.url.endsWith('/ack')
          ? new Response(null, { status: 204 })
          : Response.json([]),
    );
    const client = createClient({ address: ADDRESS, token: 'geheim', fetch: core.fetch });

    const reply = await client.chat('Merk dir, ich mag Tee');
    await client.reminders();
    await client.deleteMemory(5);
    await client.acknowledge(1700000000);

    expect(reply.actions).toEqual(['Hab ich mir gemerkt: Mag Tee.']);
    expect(core.calls.map((call) => `${call.method} ${call.url}`)).toEqual([
      `POST ${ADDRESS}/api/app/chat`,
      `GET ${ADDRESS}/api/app/reminders`,
      `DELETE ${ADDRESS}/api/app/memories/5`,
      `POST ${ADDRESS}/api/app/notifications/ack`,
    ]);
    expect(core.calls.every((call) => call.headers.Authorization === 'Bearer geheim')).toBe(true);
    expect(core.calls[0]?.body).toEqual({ text: 'Merk dir, ich mag Tee' });
    expect(core.calls[3]?.body).toEqual({ until: 1700000000 });
  });

  test('reports every failure as a code the app can translate', async () => {
    const failure = (status: number, detail = 'Eine Meldung vom Core.') =>
      answering(() => Response.json({ detail }, { status }))
        .chat('Hoi')
        .catch((error: unknown) => error);

    expect(await failure(401)).toBeInstanceOf(ApiError);
    expect(await failure(401)).toMatchObject({ code: 'unpaired', status: 401 });
    expect(await failure(503)).toMatchObject({ code: 'unavailable', status: 503 });
    expect(await failure(500)).toMatchObject({ code: 'failed', status: 500 });
    const offline = clientFor(() => Promise.reject(new TypeError('Network request failed')));
    await expect(offline.memories()).rejects.toMatchObject({ code: 'offline', status: 0 });
    // A router's web page, for example, is no Pebbo.
    const page = answering(() => new Response('<html></html>'));
    await expect(page.me()).rejects.toMatchObject({ code: 'failed', status: 0 });
  });

  test('gives up when Pebbo takes too long, later for an answer in the chat', async () => {
    vi.useFakeTimers();
    const silent = clientFor(
      (_, init) => new Promise((_resolve, reject) => init?.signal?.addEventListener('abort', () => reject(new Error('Aborted')))),
    );
    const settled: string[] = [];
    const chat = silent.chat('Hoi').catch((error: ApiError) => settled.push(`chat ${error.code}`));
    const list = silent.reminders().catch((error: ApiError) => settled.push(`list ${error.code}`));
    await vi.advanceTimersByTimeAsync(20_000);
    expect(settled).toEqual(['list timeout']);
    await vi.advanceTimersByTimeAsync(80_000);
    expect(settled).toEqual(['list timeout', 'chat timeout']);
    await Promise.all([chat, list]);
  });

  test('gives up on an answer that begins but never ends', async () => {
    vi.useFakeTimers();
    const stalled = clientFor(async (_, init) => {
      const body = new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode('{"version":'));
          init?.signal?.addEventListener('abort', () => controller.error(new Error('Aborted')));
        },
      });
      return new Response(body);
    });
    const settled: string[] = [];
    const check = stalled.me().catch((error: ApiError) => settled.push(error.code));
    await vi.advanceTimersByTimeAsync(14_999);
    expect(settled).toEqual([]);
    await vi.advanceTimersByTimeAsync(1);
    expect(settled).toEqual(['timeout']);
    await check;
  });

  test('follows no redirect', async () => {
    const core = fakeCore(() => Response.json([]));
    await clientFor(core.fetch).reminders();
    expect(core.calls[0]?.redirect).toBe('error');

    const redirected = answering(() => Object.defineProperty(Response.json([]), 'redirected', { value: true }));
    await expect(redirected.reminders()).rejects.toMatchObject({ code: 'failed' });
  });

  test('an entry that is already gone counts as deleted', async () => {
    const gone = answering(() => Response.json({ detail: 'x' }, { status: 404 }));
    await expect(gone.deleteMemory(5)).resolves.toBeUndefined();
    await expect(gone.cancelReminder(5)).resolves.toBeUndefined();
    await expect(gone.me()).rejects.toMatchObject({ code: 'failed' });
  });
});

test('pair sends the code and the phone name without a token', async () => {
  const core = fakeCore(() =>
    Response.json({ token: 'neu', phone: { id: 3, name: 'Saras Handy' }, person: { id: 2, name: 'Sara', role: 'adult' } }),
  );

  const reply = await pair(core.fetch, ADDRESS, '042817', 'Saras Handy');

  expect(reply.token).toBe('neu');
  expect(core.calls[0]).toMatchObject({ url: `${ADDRESS}/api/app/pair`, method: 'POST', body: { code: '042817', name: 'Saras Handy' } });
  expect(core.calls[0]?.headers.Authorization).toBeUndefined();
});

test('a refused code is an error of its own', async () => {
  const core = fakeCore(() => Response.json({ detail: 'Falscher Code.' }, { status: 404 }));
  await expect(pair(core.fetch, ADDRESS, '111111', '')).rejects.toMatchObject({ code: 'code', status: 404 });
});
