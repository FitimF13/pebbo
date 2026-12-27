// @vitest-environment node
/**
 * The development server must pass on the Host of its page. The core accepts a request to the
 * control centre only when its Origin is its Host (core/src/pebbo/access.py).
 */
import http from 'node:http';
import type { AddressInfo } from 'node:net';

import { createServer, type ProxyOptions } from 'vite';
import { expect, test } from 'vitest';

import config from '../../vite.config';

const configured = config.server?.proxy?.['/api'];

function port(server: { address(): AddressInfo | string | null } | null): number {
  return (server?.address() as AddressInfo).port;
}

/** Sends a POST as a page of the development server would, and returns what the core receives. */
async function receivedThrough(proxy: (target: string) => string | ProxyOptions) {
  const received: http.IncomingHttpHeaders[] = [];
  // A synthetic core on a free loopback port.
  const core = http.createServer((request, response) => {
    received.push(request.headers);
    response.end('{}');
  });
  await new Promise<void>((resolve) => core.listen(0, '127.0.0.1', resolve));
  const dev = await createServer({
    configFile: false,
    logLevel: 'silent',
    optimizeDeps: { noDiscovery: true },
    server: {
      host: '127.0.0.1',
      hmr: false,
      watch: null,
      proxy: { '/api': proxy(`http://127.0.0.1:${port(core)}`) },
    },
  });
  try {
    await dev.listen();
    const page = `127.0.0.1:${port(dev.httpServer)}`;
    await new Promise<void>((resolve, reject) => {
      const request = http.request(
        `http://${page}/api/control/people`,
        { method: 'POST', headers: { origin: `http://${page}`, 'content-type': 'application/json' } },
        (response) => response.resume().on('end', resolve),
      );
      request.on('error', reject).end('{}');
    });
    return { page, core: `127.0.0.1:${port(core)}`, headers: received[0] };
  } finally {
    await dev.close();
    await new Promise((resolve) => core.close(resolve));
  }
}

test('the proxy is configured to keep the Host of the page', () => {
  expect(configured).toEqual({ target: 'http://127.0.0.1:8100', changeOrigin: false });
  // The page asks there which language the core speaks.
  expect(config.server?.proxy?.['/health']).toEqual(configured);
});

test('a request through the configured proxy reaches the core with the Host of its page', async () => {
  const { page, headers } = await receivedThrough((target) => ({ ...(configured as ProxyOptions), target }));

  expect(headers?.host).toBe(page);
  expect(headers?.origin).toBe(`http://${page}`);
  // No forwarding headers either: the core refuses requests that carry them.
  expect(Object.keys(headers ?? {}).filter((name) => name.includes('forwarded'))).toEqual([]);
});

test('the short form would replace the Host, which the core refuses', async () => {
  const { page, core, headers } = await receivedThrough((target) => target);

  expect(headers?.host).toBe(core);
  expect(headers?.origin).toBe(`http://${page}`);
});
