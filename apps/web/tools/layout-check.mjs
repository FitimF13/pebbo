/**
 * Checks the layout of the built control centre in a real, headless Chromium: jsdom has none. It
 * looks at every section with very long names, open menus, questions and errors, in both languages,
 * and reports whatever leaves the page sideways, is cut off or cannot be reached with the Tab key.
 *
 *   pnpm --filter @pebbo/web build
 *   node apps/web/tools/layout-check.mjs --browser <path to a Chromium> [--screenshots <folder>]
 *
 * Everything stays on this computer. The page and a synthetic core come from a random port on
 * 127.0.0.1, the browser gets an empty profile that is deleted afterwards, and its proxy refuses and
 * reports every request to anywhere else. Microphone and connection are stand-ins inside the page.
 */
import { spawn } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import { tmpdir } from 'node:os';
import { extname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';

const DIST = fileURLToPath(new URL('../dist/', import.meta.url));
const { values: options } = parseArgs({ options: { browser: { type: 'string' }, screenshots: { type: 'string' } } });
if (!options.browser) throw new Error('Pass --browser with the path of a Chromium.');
if (options.screenshots) mkdirSync(options.screenshots, { recursive: true });

const SECTIONS = ['people', 'memories', 'reminders', 'routines', 'calendar', 'devices', 'integrations', 'compute', 'instances'];
/** `font` is the default text size of the browser, `zoom` the size a style on the page asks for. */
const LARGE = { width: 320, height: 640, font: 32 };
const RUNS = ['de', 'en'].flatMap((language) => [
  { name: `${language} 320px 200%`, language, scheme: 'light', ...LARGE, walk: true },
  { name: `${language} 320px 200% dark, low`, language, scheme: 'dark', ...LARGE, height: 480, walk: true },
  { name: `${language} 320px 200% by style`, language, scheme: 'light', ...LARGE, font: 16, zoom: '200%', walk: true },
  { name: `${language} 320px 100%`, language, scheme: 'light', ...LARGE, font: 16, walk: true },
  { name: `${language} 1280px light`, language, scheme: 'light', width: 1280, height: 900, font: 16, walk: true },
  { name: `${language} 1280px dark`, language, scheme: 'dark', width: 1280, height: 900, font: 16 },
]);

// A synthetic core ---------------------------------------------------------

/** As long as the core allows, and without a place to break. */
const LONG = 'Donaudampfschifffahrtsgesellschaftskapitaensmuetzenabzeichen';
const TEXT = `Synthetischer Eintrag mit ${LONG}${LONG} und noch ein paar Wörtern`;
const URL_LONG = `http://${LONG.toLowerCase()}.local:8123/api/mcp/${LONG}`;
const soon = Date.now() / 1000 + 3600;

const routine = { text: '', cooldown_minutes: 15, daily_limit: 6, created_at: 0, last_run_at: soon, description: TEXT };
const DATA = {
  '/people': [
    { id: 1, name: LONG, role: 'owner', voice_enabled: true, voice_samples: 3 },
    { id: 2, name: 'Test Person', role: 'colleague', voice_enabled: true, voice_samples: 2 },
  ],
  '/voice-claims': [{ id: 7, claimed_name: LONG, person_id: null, created_at: 0 }],
  '/memories': [
    { id: 5, person_id: 1, kind: 'fact', text: TEXT, source: 'learned', created_at: 0 },
    { id: 6, person_id: 1, kind: 'summary', text: TEXT, source: 'withdrawn', created_at: 0 },
  ],
  '/reminders': [{ id: 9, person_id: 1, text: TEXT, due_at: soon, due_text: 'morgen um 07:30' }],
  '/routines': [
    { ...routine, id: 1, person_id: 1, name: LONG, status: 'active', needs_owner: false, waiting_for_owner: false },
    { ...routine, id: 2, person_id: 2, name: `${LONG} 2`, status: 'draft', needs_owner: true, waiting_for_owner: true },
  ],
  '/routine-runs': [
    {
      id: 5,
      routine_id: 1,
      started_at: soon,
      trigger: TEXT,
      conditions: [{ text: TEXT, ok: false }],
      actions: [{ text: TEXT, ok: false, outcome: 'held' }],
      result: 'cooldown',
      dry_run: false,
    },
  ],
  '/calendar/events': [
    { event_id: 3, person_id: 1, source_id: null, title: TEXT, start: soon, end: null, all_day: true, recurring: true },
    { event_id: 4, person_id: null, source_id: 8, title: LONG, start: soon, end: null, all_day: false, recurring: false },
  ],
  '/calendar/sources': [
    {
      id: 8,
      person_id: 1,
      name: LONG,
      host: `${LONG.toLowerCase()}.example.test`,
      external: true,
      allow_external: false,
      last_synced_at: soon - 9000,
      last_error: TEXT,
    },
  ],
  '/devices': [
    { id: 3, name: LONG.slice(0, 40), board: 'esp-box-3', status: 'paired', online: true, last_seen_at: 0 },
    { id: 4, name: 'Test', board: 'esp-box-3', status: 'paired', online: false, last_seen_at: null },
    { id: 5, name: 'Test', board: 'esp-box-3', status: 'pending', online: false, last_seen_at: null },
  ],
  '/phones': { phones: [{ id: 5, person_id: 1, name: LONG, created_at: 0, last_seen_at: null }], pairings: [{ id: 1, person_id: 1, expires_at: soon }] },
  '/integrations': [
    {
      id: 1,
      name: LONG.slice(0, 40),
      url: URL_LONG,
      permission: 'everyone',
      enabled: true,
      allow_public: true,
      home_assistant: false,
      has_token: true,
      public_host: `${LONG.toLowerCase()}.example.test`,
      status: { state: 'error', message: TEXT, tools: [], live_context: false, checked_at: null },
    },
  ],
  '/compute': [
    { id: 1, name: LONG.slice(0, 40), base_url: URL_LONG, model: LONG, position: 0, reachable: true, active: true, removable: true },
    { id: 2, name: 'Test', base_url: 'http://192.0.2.7:11434/v1', model: 'test', position: 1, reachable: false, active: false, removable: true },
  ],
  '/instances': {
    name: LONG,
    address: URL_LONG,
    peers: [{ id: 1, name: LONG, address: URL_LONG, created_at: 0 }],
    handoffs: [{ id: 4, peer: LONG, direction: 'out', person: LONG, content: TEXT, status: 'pending', created_at: soon }],
  },
};
const EMPTY = { '/people': DATA['/people'], '/phones': { phones: [], pairings: [] }, '/instances': { ...DATA['/instances'], peers: [], handoffs: [] } };
const PAIRING = { id: 1, person_id: 1, expires_at: soon, code: '123456', addresses: [URL_LONG, 'http://192.0.2.7:8100'], reachable: false };
/** Case `vanish`: whether another window has removed the first body by now. */
const removed = new Set();

const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml' };

function answer(request, response) {
  const { pathname } = new URL(request.url, 'http://127.0.0.1');
  const json = (status, body) => response.writeHead(status, { 'Content-Type': 'application/json' }).end(JSON.stringify(body));
  if (pathname === '/api/offer') return json(200, {});
  if (!pathname.startsWith('/api/control/')) {
    const file = pathname === '/' ? 'index.html' : pathname.slice(1);
    if (!/^[\w/-]+(\.[\w-]+)+$/.test(file)) return json(404, {});
    try {
      const content = readFileSync(join(DIST, file));
      return response.writeHead(200, { 'Content-Type': TYPES[extname(file)] ?? 'application/octet-stream' }).end(content);
    } catch {
      return json(404, {});
    }
  }
  const path = pathname.slice('/api/control'.length);
  const page = new URL(request.headers.referer ?? 'http://127.0.0.1/').searchParams;
  const [kind, run] = [page.get('case'), page.get('run')];
  if (request.method === 'GET') {
    if (kind === 'down' && path !== '/people' && path !== '/voice-claims') return json(500, { detail: TEXT });
    if (kind === 'empty') return json(200, EMPTY[path] ?? []);
    if (path === '/devices' && removed.has(run)) return json(200, DATA['/devices'].slice(1));
    return json(200, DATA[path] ?? []);
  }
  if (request.method === 'DELETE') return json(409, { detail: `${TEXT}. ${TEXT}` });
  return json(200, path === '/phones/pairings' ? PAIRING : path.endsWith('/test') ? { say: TEXT, run: {} } : {});
}

// The browser --------------------------------------------------------------

const listen = (server) => new Promise((done) => server.listen(0, '127.0.0.1', () => done(server.address().port)));
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

async function until(what, check, ms = 10_000) {
  for (const end = Date.now() + ms; Date.now() < end; await sleep(25)) {
    const found = await check();
    if (found) return found;
  }
  throw new Error(`Waited too long: ${what}`);
}

/** Refuses everything. The browser does not ask a proxy for 127.0.0.1. */
const refused = new Set();
const proxy = http.createServer((request, response) => {
  refused.add(request.url);
  response.writeHead(403).end();
});
proxy.on('connect', (request, socket) => {
  refused.add(request.url);
  socket.on('error', () => undefined);
  socket.end('HTTP/1.1 403 Forbidden\r\n\r\n');
});

function launch(profile, proxyServer) {
  return spawn(
    options.browser,
    [
      '--headless',
      '--remote-debugging-port=0',
      `--user-data-dir=${profile}`,
      `--proxy-server=${proxyServer}`,
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
      '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
      '--disable-background-networking',
      '--disable-breakpad',
      '--disable-client-side-phishing-detection',
      '--disable-component-update',
      '--disable-crash-reporter',
      '--disable-default-apps',
      '--disable-domain-reliability',
      '--disable-extensions',
      '--disable-features=MediaRouter,OptimizationHints,Translate,AutofillServerCommunication,CertificateTransparencyComponentUpdater',
      '--disable-field-trial-config',
      '--disable-sync',
      '--metrics-recording-only',
      '--mute-audio',
      '--no-default-browser-check',
      '--no-first-run',
      '--no-pings',
      'about:blank',
    ],
    { stdio: 'ignore' },
  );
}

async function connect(profile) {
  const port = await until('the browser starts', () => {
    try {
      return readFileSync(join(profile, 'DevToolsActivePort'), 'utf8').split('\n');
    } catch {
      return undefined;
    }
  }, 30_000);
  const socket = new WebSocket(`ws://127.0.0.1:${port[0]}${port[1]}`);
  await new Promise((done, failed) => Object.assign(socket, { onopen: done, onerror: failed }));
  const waiting = new Map();
  let last = 0;
  socket.onmessage = ({ data }) => {
    const { id, result, error } = JSON.parse(data);
    const call = waiting.get(id);
    waiting.delete(id);
    if (error) call?.failed(new Error(error.message));
    else call?.done(result);
  };
  return (method, params = {}, sessionId = undefined) =>
    new Promise((done, failed) => {
      waiting.set(++last, { done, failed });
      socket.send(JSON.stringify({ id: last, method, params, sessionId }));
    });
}

// Inside the page ----------------------------------------------------------

/** Runs before the app: no microphone and no connection, only something that looks like them. */
function standIns(language) {
  localStorage.setItem('pebbo.language', language);
  localStorage.setItem('pebbo.motion', 'reduced');
  navigator.mediaDevices.getUserMedia = async () => new MediaStream();
  window.RTCPeerConnection = class {
    iceGatheringState = 'complete';
    connectionState = 'new';
    createDataChannel = () => ({ send() {} });
    createOffer = async () => ({});
    setLocalDescription = async () => undefined;
    setRemoteDescription = async () => {
      this.connectionState = 'connected';
      this.onconnectionstatechange();
    };
    close() {}
  };
}

/** What leaves the page sideways, scrolls sideways or does not fit into its own box. */
function measure() {
  const root = document.documentElement;
  const width = root.clientWidth;
  const found = new Map();
  const nameOf = (element) => `${element.tagName.toLowerCase()}.${element.className} “${(element.innerText ?? element.value ?? '').slice(0, 30).replaceAll('\n', ' ')}”`;
  for (const element of document.body.querySelectorAll('*')) {
    // The words of the first are for screen readers only, the second is a drawing.
    if (!element.checkVisibility() || element.closest('.visually-hidden, svg')) continue;
    const style = getComputedStyle(element);
    if (style.clipPath !== 'none' || style.opacity === '0') continue;
    const box = element.getBoundingClientRect();
    if (box.width === 0) continue;
    if (box.left < -1 || box.right > width + 1) found.set(element, `reaches from ${Math.round(box.left)} to ${Math.round(box.right)} of ${width} px`);
    // Native fields scroll their own text.
    const inner = element.matches('input') || style.display === 'inline' ? 0 : element.scrollWidth - element.clientWidth;
    if (inner > 1) found.set(element, `has content ${inner} px wider than itself`);
  }
  const tray = document.querySelector('.tray');
  if (tray.getBoundingClientRect().top < 0) found.set(tray, 'reaches beyond the top of the window');
  // What contains them is too wide as well, which says nothing new.
  const causes = [...found].filter(([element]) => ![...found.keys()].some((other) => other !== element && element.contains(other)));
  return [
    ...(root.scrollWidth > width ? [`the page is ${root.scrollWidth} of ${width} px wide`] : []),
    ...causes.map(([element, problem]) => `${nameOf(element)} ${problem}`),
  ];
}

/** Whether the control with the keyboard focus can be seen, and which one it is. */
function focused() {
  const control = document.activeElement;
  if (!control || control === document.body) return {};
  const all = [...document.querySelectorAll('*')];
  const box = control.getBoundingClientRect();
  const label = control.labels?.[0];
  const name = `${control.tagName.toLowerCase()} “${control.getAttribute('aria-label') ?? label?.innerText ?? control.innerText}”`.slice(0, 90).replaceAll('\n', ' ');
  // Errors at the bottom may take a part of the window. What is taller than the rest cannot fit.
  const errors = document.querySelector('.tray-errors');
  const room = errors?.childElementCount && !errors.contains(control) ? errors.getBoundingClientRect().top : innerHeight;
  const tall = box.height > room - Math.min(room / 4, 144);
  const [top, bottom] = tall ? [Math.max(box.top, 0), Math.min(box.bottom, room)] : [box.top, box.bottom];
  const seen = (y) => {
    const there = document.elementFromPoint(box.left + box.width / 2, y);
    return there !== null && (control.contains(there) || there.contains(control) || label?.contains(there));
  };
  const hidden = (tall ? [(top + bottom) / 2] : [top + 4, (top + bottom) / 2, bottom - 4]).some((y) => !seen(y));
  return { index: all.indexOf(control), name, problem: hidden ? `is covered or outside, from ${Math.round(box.top)} to ${Math.round(box.bottom)}` : '' };
}

// The checks ---------------------------------------------------------------

async function check(call, origin, run) {
  const problems = [];
  // A context of its own, because the page remembers its language.
  const { browserContextId } = await call('Target.createBrowserContext', { proxyServer: refusing });
  const { targetId } = await call('Target.createTarget', { url: 'about:blank', browserContextId });
  const { sessionId } = await call('Target.attachToTarget', { targetId, flatten: true });
  const page = (method, params) => call(method, params, sessionId);
  const evaluate = async (code, ...values) => {
    const expression = typeof code === 'function' ? `(${code})(${values.map((value) => JSON.stringify(value)).join()})` : code;
    const { result, exceptionDetails } = await page('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (exceptionDetails) throw new Error(`${run.name}: ${exceptionDetails.exception?.description ?? exceptionDetails.text}`);
    return result.value;
  };
  const click = (selector, index = 0) =>
    evaluate(
      (which, at) => {
        const target = [...document.querySelectorAll(which)].at(at);
        if (!target) throw new Error(`Nothing to click: ${which}`);
        target.focus();
        target.click();
        return new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
      },
      selector,
      index,
    );
  const key = async (name, code, modifiers = 0) => {
    for (const type of ['keyDown', 'keyUp']) {
      await page('Input.dispatchKeyEvent', {
        type,
        key: name,
        code: name === ' ' ? 'Space' : name,
        ...(name === ' ' && type === 'keyDown' ? { text: ' ' } : {}),
        windowsVirtualKeyCode: code,
        modifiers,
      });
    }
  };
  const look = async (state) => {
    for (const problem of await evaluate(measure)) problems.push(`${run.name}, ${state}: ${problem}`);
    if (!options.screenshots) return;
    const { data } = await page('Page.captureScreenshot', { format: 'png' });
    writeFileSync(join(options.screenshots, `${run.name}, ${state}.png`.replace(/[^\w.-]+/g, '-')), data, 'base64');
  };
  /** Goes through everything with the Tab key, forwards and with Shift back again. */
  const walk = async (state) => {
    if (!run.walk) return;
    await walkOneWay(state, 0);
    await walkOneWay(`${state}, backwards`, 8);
  };
  const walkOneWay = async (state, modifiers) => {
    const seen = new Set();
    // In a dialog, the way round leads out of the page and in again.
    for (let outside = 0; outside < 2; ) {
      await key('Tab', 9, modifiers);
      const { index, name, problem } = await evaluate(focused);
      if (seen.has(index)) break;
      if (index === undefined) {
        outside++;
        continue;
      }
      seen.add(index);
      if (problem) problems.push(`${run.name}, ${state}: ${name} ${problem}`);
    }
    if (seen.size < 2) problems.push(`${run.name}, ${state}: the Tab key reached ${seen.size} controls`);
  };
  const open = async (section, kind = 'long') => {
    await page('Page.navigate', { url: `${origin}/?case=${kind}&run=${encodeURIComponent(run.name)}#/control/${section}` });
    const loaded = () => location.search.length > 1 && document.querySelector('.control-main .panel') && !document.querySelector('.loading');
    await until(`${run.name} ${section}`, () => evaluate(loaded).catch(() => false));
    await evaluate(() => document.fonts.ready.then(() => undefined));
  };
  const errors = (count) => until(`${count} errors`, () => evaluate((wanted) => document.querySelectorAll('.tray [role=alert]').length === wanted, count));
  const refuse = async (index, count) => {
    await click('.entries .button-danger', index);
    await click('.dialog .button-danger-solid');
    await errors(count);
  };

  await page('Page.enable');
  await page('Emulation.setFocusEmulationEnabled', { enabled: true });
  await page('Emulation.setDeviceMetricsOverride', { width: run.width, height: run.height, deviceScaleFactor: 1, mobile: false });
  await page('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: run.scheme }] });
  await page('Page.setFontSizes', { fontSizes: { standard: run.font } });
  const style = `addEventListener('DOMContentLoaded', () => { document.documentElement.style.fontSize = ${JSON.stringify(run.zoom ?? '')}; });`;
  await page('Page.addScriptToEvaluateOnNewDocument', { source: `(${standIns})(${JSON.stringify(run.language)}); ${style}` });

  for (const section of SECTIONS) {
    await open(section);
    const size = await evaluate(() => [innerWidth, parseFloat(getComputedStyle(document.documentElement).fontSize)].join());
    const expected = [run.width, run.zoom ? 32 : run.font].join();
    if (size !== expected) throw new Error(`${run.name}: width and text size are ${size} instead of ${expected}`);
    await look(section);
    await walk(section);
    if (section === 'routines') {
      await click('.entry-actions [aria-expanded]');
      await look(`${section} history`);
    }
    if (section === 'memories' && run.width < 800) {
      // A list to choose from, with the longest name in it.
      await evaluate(() => document.querySelector('.card select').focus());
      await key(' ', 32);
      await until('the list opens', () => evaluate(() => document.querySelector('.card select').matches(':open')));
      await look(`${section} choice`);
      await key('Escape', 27);
    }
    if (section === 'devices' || section === 'integrations') {
      await click('.entry-actions [aria-expanded]');
      await look(`${section} form in an entry`);
    }
    // Asks before something is gone, then the core refuses with a long reason.
    await click('.entries .button-danger');
    await look(`${section} question`);
    await walk(`${section} question`);
    await click('.dialog .button-danger-solid');
    await errors(1);
    await look(`${section} error`);
    await open(section, 'down');
    await look(`${section} not loaded`);
    await open(section, 'empty');
    await look(`${section} empty`);
  }

  // Two errors, a success, a pairing code and the menu together.
  await open('devices');
  await click('.card .button-primary', -1);
  await until('the pairing code', () => evaluate(() => document.querySelector('.pairing') !== null));
  await look('pairing');
  await refuse(0, 1);
  await refuse(-1, 2);
  await click('.entry-actions [aria-expanded]');
  await click('.inline-form .button');
  await until('a notice', () => evaluate(() => document.querySelector('.notice').dataset.visible === 'true'));
  await look('two errors and a notice');
  // The notice goes by itself.
  await until('the end of the notice', () => evaluate(() => document.querySelector('.notice').dataset.visible === 'false'));
  await walk('two errors');
  if (run.width < 800) {
    await click('.rail-menu');
    await look('menu');
    await walk('menu');
  }

  // The bar with the button to mute, which is there while Pebbo is awake.
  await evaluate(() => void (location.hash = '#/'));
  await click('.button-wake');
  await until('connected', () => evaluate(() => document.querySelector('.stage-controls [aria-pressed]') !== null));
  await evaluate(() => void (location.hash = '#/control/people'));
  await until('the button to mute', () => evaluate(() => document.querySelector('.rail-mute') !== null));
  await look('awake');
  await walk('awake');

  // The entry behind an open question disappears on a refresh. Afterwards the focus is on the next one.
  await open('devices', 'vanish');
  await click('.entries .button-danger');
  removed.add(run.name);
  await until('the refresh', () => evaluate(() => document.querySelectorAll('.entry').length === 2));
  await key('Escape', 27);
  const place = () => evaluate(() => document.activeElement.matches('.entry') && document.activeElement.querySelector('.entry-title').innerText);
  await until(`${run.name}: the focus on the next entry`, async () => String(await place()).startsWith('Test'));
  await call('Target.disposeBrowserContext', { browserContextId });
  return problems;
}

const profile = mkdtempSync(join(tmpdir(), 'pebbo-layout-'));
const server = http.createServer(answer);
const origin = `http://127.0.0.1:${await listen(server)}`;
const refusing = `http://127.0.0.1:${await listen(proxy)}`;
const browser = launch(profile, refusing);
const exited = new Promise((done) => browser.once('exit', done));
let call;
try {
  call = await connect(resolve(profile));
  const { product } = await call('Browser.getVersion');
  const results = await Promise.all(RUNS.map((run) => check(call, origin, run)));
  const problems = [...results.flat(), ...[...refused].map((url) => `The browser asked for ${url}`)];
  for (const problem of problems) console.log(problem);
  console.log(`${product}: ${RUNS.length} runs, ${problems.length} problems`);
  process.exitCode = problems.length ? 1 : 0;
} finally {
  await Promise.race([call?.('Browser.close').catch(() => undefined), sleep(2000)]);
  browser.kill();
  await Promise.race([exited, sleep(5000)]);
  server.close();
  server.closeAllConnections();
  proxy.close();
  proxy.closeAllConnections();
  rmSync(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
}
process.exit();
