import { describe, expect, test, vi } from 'vitest';
import { pairingLink, parsePairingLink } from '@pebbo/contracts';
import type { Fetch } from './api/client';
import { appendMessages, markFailed, myMessage, pebboMessage, sentAgain, VISIBLE_MESSAGES, withoutMessage } from './chat';
import { AppError, errorCode } from './errors';
import { forgetCredentials, isAttemptWith, loadCredentials, pairPhone, rememberName, unpairPhone } from './pairing';
import type { ValueStore } from './storage';

vi.mock('expo', () => ({ uuid: { v4: () => crypto.randomUUID() } }));

function memoryStore(initial: string | null = null): ValueStore & { value: string | null } {
  const store = {
    value: initial,
    load: async () => store.value,
    save: async (value: string) => {
      store.value = value;
    },
    clear: async () => {
      store.value = null;
    },
  };
  return store;
}

const paired: Fetch = async (url, init) => {
  if (url.endsWith('/api/app/me')) return Response.json({});
  const { code, name } = JSON.parse(String(init?.body)) as { code: string; name: string };
  if (!url.endsWith('/api/app/pair') || code !== '042817') return Response.json({ detail: 'Falscher Code.' }, { status: 404 });
  return Response.json({ token: 'tok', phone: { id: 7, name }, person: { id: 2, name: 'Sara', role: 'adult' } });
};

describe('pairPhone', () => {
  test('pairs from the scanned QR code and keeps the token in the store', async () => {
    const target = parsePairingLink(pairingLink({ address: 'http://192.168.1.20:8100', code: '042817' }));
    expect(target).toBeDefined();
    const store = memoryStore();

    const credentials = await pairPhone({ ...target!, name: '  Saras Handy ' }, { fetch: paired, store });

    expect(credentials).toEqual({
      address: 'http://192.168.1.20:8100',
      token: 'tok',
      phoneId: 7,
      phoneName: 'Saras Handy',
      person: { id: 2, name: 'Sara', role: 'adult' },
    });
    expect(await loadCredentials(store)).toEqual(credentials);
  });

  test('accepts a typed address and a code with spaces', async () => {
    const store = memoryStore();
    const credentials = await pairPhone({ address: '192.168.1.20', code: '042 817', name: '' }, { fetch: paired, store });
    expect(credentials.address).toBe('http://192.168.1.20:8100');
    expect(credentials.phoneName).toBe('');
  });

  test('stores nothing when the code is wrong or malformed', async () => {
    const store = memoryStore();
    const attempt = (address: string, code: string) =>
      pairPhone({ address, code, name: 'x' }, { fetch: paired, store }).then(() => 'paired', errorCode);
    expect(await attempt('192.168.1.20', '111111')).toBe('code');
    expect(await attempt('192.168.1.20', '123')).toBe('codeFormat');
    expect(await attempt('', '042817')).toBe('addressEmpty');
    expect(await attempt('https://pebbo.example.org', '042817')).toBe('addressPublic');
    expect(store.value).toBeNull();
  });

  test('says when the access cannot be kept', async () => {
    const store = { ...memoryStore(), save: () => Promise.reject(new Error('locked')) };
    const input = { address: '192.168.1.20', code: '042817', name: 'x' };
    await expect(pairPhone(input, { fetch: paired, store })).rejects.toMatchObject({ code: 'storage' });
  });
});

describe('stored credentials', () => {
  test('broken credentials count as not paired and are removed', async () => {
    const store = memoryStore('{"address": 3}');
    expect(await loadCredentials(store)).toBeUndefined();
    expect(store.value).toBeNull();
    expect(await loadCredentials(memoryStore('kein json'))).toBeUndefined();
  });

  test('an address outside the local network is not used any more', async () => {
    const credentials = { token: 'tok', phoneId: 7, phoneName: 'x', person: { id: 2, name: 'Sara', role: 'adult' } };
    const store = memoryStore(JSON.stringify({ ...credentials, address: 'http://pebbo.example.org' }));
    expect(await loadCredentials(store)).toBeUndefined();
    expect(store.value).toBeNull();
  });

  test('unpairing forgets the token in any case and tells whether Pebbo knows', async () => {
    const unpair = async (answer: () => Promise<void>) => {
      const store = memoryStore('{"token": "x"}');
      const told = await unpairPhone(answer, store, 'x');
      expect(store.value).toBeNull();
      return told;
    };
    expect(await unpair(async () => undefined)).toBe(true);
    // A refusal can come from another Pebbo with the same address.
    expect(await unpair(() => Promise.reject(new AppError('unpaired')))).toBe(false);
    expect(await unpair(() => Promise.reject(new AppError('offline')))).toBe(false);
  });

  test('forgetting one pairing keeps a newer one', async () => {
    const input = { address: '192.168.1.20', code: '042817', name: 'x' };
    const store = memoryStore();
    await pairPhone(input, { fetch: paired, store });
    await forgetCredentials(store, 'older');
    await unpairPhone(async () => undefined, store, 'older');
    expect(await loadCredentials(store)).toMatchObject({ token: 'tok' });
    await forgetCredentials(store, 'tok');
    expect(store.value).toBeNull();
  });

  test('a name that Pebbo gives itself is kept, but brings no access back', async () => {
    const store = memoryStore();
    const access = await pairPhone({ address: '192.168.1.20', code: '042817', name: 'x' }, { fetch: paired, store });
    // A core that does not say its name, or something else than a name.
    for (const none of [undefined, '  ', 7]) expect(await rememberName(store, access, none)).toBe(access);
    const named = await rememberName(store, access, ' Büro ');
    expect(await loadCredentials(store)).toEqual({ ...access, instance: 'Büro' });
    await forgetCredentials(store, access.token);
    await rememberName(store, named, 'Werkstatt');
    expect(store.value).toBeNull();
    await store.save(JSON.stringify({ ...access, token: 'newer' }));
    await rememberName(store, named, 'Werkstatt');
    expect(await loadCredentials(store)).toEqual({ ...access, token: 'newer' });
  });

  test('credentials that cannot be read are forgotten too', async () => {
    const store = memoryStore('x');
    await forgetCredentials({ ...store, load: () => Promise.reject(new Error('broken')), clear: store.clear }, 'tok');
    expect(store.value).toBeNull();
  });
});

describe('chat messages', () => {
  test('keeps Pebbo’s actions and a known emotion', () => {
    const reply = { answer: 'Gern!', emotion: 'happy', actions: ['Hab ich mir gemerkt: Mag Tee.'] };
    expect(pebboMessage(reply)).toMatchObject({
      message: { from: 'pebbo', text: 'Gern!', actions: reply.actions },
      emotion: 'happy',
    });
    expect(pebboMessage({ ...reply, emotion: 'ignore' }).emotion).toBe('neutral');
  });

  test('a message sent again is the same one, and once nobody knows what became of it, that stays so', () => {
    const first = myMessage('Licht an');
    const after = (message: typeof first, code: Parameters<typeof markFailed>[2]) => {
      const failed = markFailed([message], message.id, code)[0];
      if (!failed) throw new Error('The message is gone');
      return sentAgain(failed);
    };
    expect(after(first, 'relayDown')).toEqual({ ...first, unsure: false });
    const unsure = after(first, 'timeout');
    expect(unsure).toEqual({ ...first, unsure: true });
    expect(after(unsure, 'relayUntrusted')).toEqual(unsure);
    expect(myMessage('Licht an').id).not.toBe(first.id);
  });

  test('marks failed messages and keeps only the latest on screen', () => {
    const first = myMessage(' Hallo ');
    expect(first.text).toBe('Hallo');
    expect(markFailed([first], first.id, 'offline')[0]?.failed).toBe('offline');
    expect(withoutMessage([first], first.id)).toEqual([]);
    const many = Array.from({ length: VISIBLE_MESSAGES + 5 }, (_, n) => myMessage(`Nachricht ${n}`));
    const shown = appendMessages([], ...many);
    expect(shown).toHaveLength(VISIBLE_MESSAGES);
    expect(shown.at(-1)?.text).toBe(`Nachricht ${VISIBLE_MESSAGES + 4}`);
  });
});

test.each([
  ['the same address and code', 'http://192.168.1.20:8100', '042817', true],
  ['the address typed without scheme and port', ' 192.168.1.20 ', '042817', true],
  ['another code', 'http://192.168.1.20:8100', '042818', false],
  ['another address', 'http://192.168.1.21:8100', '042817', false],
  ['another port', 'http://192.168.1.20:8200', '042817', false],
  ['an unusable address', 'pebbo.example.org', '042817', false],
])('isAttemptWith compares an attempt with a QR code: %s', (_, address, code, same) => {
  expect(isAttemptWith({ address: 'http://192.168.1.20:8100', code: '042817' }, { address, code })).toBe(same);
});
