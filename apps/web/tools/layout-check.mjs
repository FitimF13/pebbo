/**
 * Checks the layout of the built web app in a real, headless Chromium: jsdom has none. It looks at
 * the face view with long captions and at every section of the control centre with very long names,
 * open menus, questions and errors, in both languages, and reports whatever leaves the page sideways,
 * is cut off or cannot be reached with the Tab key. It also presses what is next to the open menu
 * with a mouse and a finger.
 *
 *   pnpm --filter @pebbo/web build
 *   node apps/web/tools/layout-check.mjs --browser <path to a Chromium> [--screenshots <folder>]
 *
 * Everything stays inside this script. The browser gets an empty profile that is deleted afterwards
 * and sends every request, also those to this computer, to one server on a random port of 127.0.0.1.
 * That server is the page and a synthetic core. It passes nothing on, and refuses and reports every
 * request for another address or port. Microphone and connection are stand-ins inside the page.
 */
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import { tmpdir } from 'node:os';
import { extname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';

const DIST = fileURLToPath(new URL('../dist/', import.meta.url));
const { values: options } = parseArgs({ options: { browser: { type: 'string' }, screenshots: { type: 'string' } } });
if (!options.browser) throw new Error('Pass --browser with the path of a Chromium.');
if (!existsSync(join(DIST, 'index.html'))) throw new Error('Build the web app first.');
if (options.screenshots) mkdirSync(options.screenshots, { recursive: true });

const SECTIONS = ['people', 'memories', 'reminders', 'approvals', 'routines', 'calendar', 'devices', 'integrations', 'compute', 'instances'];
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
/** Large enough to see something below the open menu, also with a notice above the first list. */
const POINTER_RUNS = [
  { name: 'de 700px pointer', language: 'de', scheme: 'light', width: 700, height: 1200, font: 16 },
  { name: 'en 840px pointer', language: 'en', scheme: 'light', width: 840, height: 1200, font: 16 },
];

// A synthetic core ---------------------------------------------------------

/** As long as the core allows, and without a place to break. */
const LONG = 'Donaudampfschifffahrtsgesellschaftskapitaensmuetzenabzeichen';
const TEXT = `Synthetischer Eintrag mit ${LONG}${LONG} und noch ein paar Wörtern`;
const URL_LONG = `http://${LONG.toLowerCase()}.local:8123/api/mcp/${LONG}`;
const soon = Date.now() / 1000 + 3600;

const routine = {
  version: 'synthetic',
  text: '',
  // Six separate days make the longest line of days.
  trigger: { type: 'time', at: '07:30', weekdays: [0, 1, 2, 3, 4, 5] },
  conditions: [{ type: 'weekday', days: [0, 1, 2, 3, 4, 5] }],
  // Two spoken steps, so that the form to edit has a named field for each.
  actions: [{ type: 'say', text: TEXT }, { type: 'tool', tool: LONG, arguments: {} }, { type: 'remind', text: LONG, in_minutes: 5 }],
  cooldown_minutes: 15,
  daily_limit: 6,
  created_at: 0,
  last_run_at: soon,
  description: TEXT,
};
/** One request that both can be decided and names everything as long as possible. */
const approval = {
  id: 4,
  tool: LONG,
  source: `mcp:${LONG}`,
  arguments: { name: TEXT, [LONG]: [LONG, 1, true], number: 2 ** 60 },
  targets: [{ name: TEXT, domain: 'lock', area: LONG, kind: '' }, { name: LONG, domain: LONG, area: '', kind: LONG }],
  policy: 'owner',
  reason: LONG,
  origin: 'routine:1',
  actor: { id: 1, name: LONG },
  requester: { id: 2, name: `${LONG} 2` },
  approver: { id: 1, name: LONG },
  status: 'pending',
  outcome: '',
  created_at: soon - 3600,
  expires_at: soon,
  decided_at: null,
  can_approve: true,
  can_deny: true,
};
const CLOSED = [['done', 'done'], ['failed', 'failed'], ['failed', 'interrupted'], ['denied', ''], ['revoked', ''], ['expired', ''], ['invalid', 'routine'], ['invalid', 'voice'], ['invalid', LONG]];
const DATA = {
  '/people': [
    { id: 1, name: LONG, role: 'owner', voice_enabled: true, voice_samples: 3, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'control centre' },
    { id: 2, name: 'Test Person', role: 'colleague', voice_enabled: true, voice_samples: 2, voice_status: 'on', voice_agreed_at: 0, voice_agreed_via: 'phone' },
  ],
  '/voice-claims': [{ id: 7, claimed_name: LONG, person_id: null, created_at: 0, outdated: false, agreed: true, candidates: [1, 2] }],
  '/memories': [
    { id: 5, person_id: 1, kind: 'fact', text: TEXT, source: 'learned', created_at: 0 },
    { id: 6, person_id: 1, kind: 'summary', text: TEXT, source: 'withdrawn', created_at: 0 },
  ],
  '/reminders': [{ id: 9, person_id: 1, text: TEXT, due_at: soon, due_text: 'morgen um 07:30' }],
  '/approvals': [
    approval,
    { ...approval, id: 5, expires_at: soon + 1 },
    // Someone else confirms this one, and its arguments are withheld.
    { ...approval, id: 6, expires_at: soon + 2, source: 'pebbo', targets: [], arguments: null, can_approve: false },
    ...CLOSED.map(([status, outcome], index) => ({
      ...approval,
      id: 10 + index,
      status,
      outcome,
      arguments: {},
      decided_at: soon - 3000,
      can_approve: false,
      can_deny: false,
    })),
  ],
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
  '/calendar/zone': { time_zone: 'America/Argentina/ComodRivadavia' },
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
  '/phones': { phones: [{ id: 5, person_id: 1, name: LONG, created_at: 0, last_seen_at: null }], pairings: [{ id: 1, person_id: 1, seconds_left: 540 }, { id: 2, person_id: 1, seconds_left: 60 }], ended: [{ id: 3, person_id: 1, reason: 'unfinished' }] },
  '/relay': { enabled: true, address: `wss://${LONG.toLowerCase()}.example.test`, state: 'refused', admission: LONG + LONG, identity: 'ready' },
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
  '/providers': [
    {
      id: 1,
      name: LONG.slice(0, 40),
      base_url: `https://${LONG.toLowerCase()}.example.test/v1`,
      host: `${LONG.toLowerCase()}.example.test`,
      model: LONG,
      enabled: true,
      consents: [{ person_id: 1, agreed_at: 0, daily_limit: 10, by_itself: true, used_today: 3, locked: true }],
      last_answer: { person_id: 1, host: LONG, at: 0, seconds: 1.4, outcome: 'answered', status: 200 },
      last_error: { person_id: 1, host: LONG, at: 0, seconds: 12, outcome: 'refused', status: 401 },
    },
  ],
  '/providers/requests': [
    { person_id: 1, host: `${LONG.toLowerCase()}.example.test`, at: 0, seconds: 1.4, outcome: 'answered', status: null },
    { person_id: null, host: 'provider.example', at: 0, seconds: null, outcome: 'open', status: null },
    { person_id: 1, host: 'provider.example', at: 0, seconds: 12, outcome: 'error', status: 503 },
  ],
  '/instances': {
    name: LONG,
    address: URL_LONG,
    peers: [{ id: 1, name: LONG, address: URL_LONG, created_at: 0 }],
    handoffs: [{ id: 4, peer: LONG, direction: 'out', person: LONG, content: TEXT, status: 'pending', created_at: soon }],
  },
};
const EMPTY = { '/people': DATA['/people'], '/calendar/zone': DATA['/calendar/zone'], '/phones': { phones: [], pairings: [], ended: [] }, '/relay': { enabled: false, address: '', state: 'off', admission: '', identity: 'missing' }, '/instances': { ...DATA['/instances'], peers: [], handoffs: [] } };
const PAIRING = { id: 1, person_id: 1, seconds_left: 540, code: '123456', addresses: [URL_LONG, 'http://192.0.2.7:8100'], reachable: false };
/** What a provider would get, with a question that stays at home and says why. */
const PREVIEW = {
  kind: 'private',
  reason: 'stored',
  on_request: false,
  by_itself: false,
  url: `https://${LONG.toLowerCase()}.example.test/v1/chat/completions`,
  content: JSON.stringify({ model: LONG, messages: [{ role: 'user', content: `${TEXT} ${LONG}` }], stream: false }, null, 2),
  seen: 'synthetic',
};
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
  // A relay is removed by saving an empty address.
  if (request.method === 'DELETE' || path === '/relay') return json(409, { detail: `${TEXT}. ${TEXT}` });
  if (path === '/providers/1/preview') return json(200, PREVIEW);
  return json(200, path === '/phones/pairings' ? PAIRING : path.endsWith('/test') ? { say: TEXT, run: {} } : {});
}

// The browser --------------------------------------------------------------

const listen = (server) =>
  new Promise((done, failed) => server.once('error', failed).listen(0, '127.0.0.1', () => done(server.address().port)));
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

async function until(what, check, ms = 10_000) {
  for (const end = Date.now() + ms; Date.now() < end; await sleep(25)) {
    const found = await check();
    if (found) return found;
  }
  throw new Error(`Waited too long: ${what}`);
}

function within(ms, what, promise) {
  let timer;
  const late = new Promise((_, failed) => {
    timer = setTimeout(() => failed(new Error(`No answer within ${ms / 1000} s: ${what}`)), ms);
  });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

/**
 * The page, the synthetic core and the proxy of the browser in one. The browser asks for everything
 * with its full address, and only the one of this server gets an answer. Nothing is passed on.
 */
let origin;
const refused = new Set();
const server = http.createServer((request, response) => {
  if (request.url.startsWith(`${origin}/`)) return answer(request, response);
  refused.add(request.url);
  response.writeHead(403).end();
});
// Tunnels, for encrypted connections and WebSockets.
server.on('connect', (request, socket) => {
  refused.add(request.url);
  socket.on('error', () => undefined);
  socket.end('HTTP/1.1 403 Forbidden\r\n\r\n');
});

/** Without the last rule, the browser would ask services on this computer directly. */
const PROXY = () => ({ proxyServer: origin, proxyBypassList: '<-loopback>' });

function launch(profile) {
  return spawn(
    options.browser,
    [
      '--headless',
      '--remote-debugging-port=0',
      `--user-data-dir=${profile}`,
      `--proxy-server=${PROXY().proxyServer}`,
      `--proxy-bypass-list=${PROXY().proxyBypassList}`,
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

/** `lost` is told once when the connection ends. Every open and later call fails then. */
async function connect(profile, lost) {
  const port = await until('the browser starts', () => {
    try {
      const lines = readFileSync(join(profile, 'DevToolsActivePort'), 'utf8').split('\n');
      return lines.length > 1 && lines;
    } catch {
      return undefined;
    }
  }, 30_000);
  const socket = new WebSocket(`ws://127.0.0.1:${port[0]}${port[1]}`);
  const waiting = new Map();
  let ended;
  const end = (why) => {
    if (ended) return;
    ended = new Error(why);
    for (const { failed } of waiting.values()) failed(ended);
    waiting.clear();
    lost(ended);
  };
  socket.onclose = () => end('The connection to the browser ended.');
  socket.onerror = () => end('The connection to the browser failed.');
  await within(10_000, 'the connection to the browser', new Promise((done) => (socket.onopen = done)));
  let last = 0;
  socket.onmessage = ({ data }) => {
    const { id, result, error } = JSON.parse(data);
    const call = waiting.get(id);
    waiting.delete(id);
    if (error) call?.failed(new Error(error.message));
    else call?.done(result);
  };
  return (method, params = {}, sessionId = undefined) => {
    if (ended) return Promise.reject(ended);
    const id = ++last;
    const result = new Promise((done, failed) => {
      waiting.set(id, { done, failed });
      socket.send(JSON.stringify({ id, method, params, sessionId }));
    });
    return within(30_000, method, result).finally(() => waiting.delete(id));
  };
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
    createDataChannel = () => (window.channel = { send() {} });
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
    // Native fields scroll their own text. The desk of the face view is wider than the window on purpose.
    const inner = element.matches('input, .stage, .console') || style.display === 'inline' ? 0 : element.scrollWidth - element.clientWidth;
    if (inner > 1) found.set(element, `has content ${inner} px wider than itself`);
  }
  const tray = document.querySelector('.tray');
  // The face view has none.
  if (tray?.getBoundingClientRect().top < 0) found.set(tray, 'reaches beyond the top of the window');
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

/** The first button below the open menu that can be seen, and from now on a note of every click. */
function nextToMenu() {
  const middle = (element) => {
    const box = element.getBoundingClientRect();
    return [box.left + box.width / 2, box.top + box.height / 2];
  };
  const target = [...document.querySelectorAll('.control-main button:enabled')].find((element) => element.contains(document.elementFromPoint(...middle(element))));
  if (!target) return null;
  window.pressed = { target, clicks: [] };
  const note = (event) => {
    window.pressed.clicks.push(event.target);
    event.preventDefault();
    event.stopImmediatePropagation();
  };
  window.addEventListener('click', note, true);
  const [x, y] = middle(target);
  return { x, y, name: target.getAttribute('aria-label') ?? target.innerText };
}

// The checks ---------------------------------------------------------------

/** Opens a page of its own for a run, with what the checks need to work with it. */
async function prepare(call, run) {
  const problems = [];
  // A context of its own, because the page remembers its language.
  const { browserContextId } = await call('Target.createBrowserContext', PROXY());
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
    let last;
    let stays = 0;
    // In a dialog, the way round leads out of the page and in again.
    for (let outside = 0; outside < 2; ) {
      await key('Tab', 9, modifiers);
      const { index, name, problem } = await evaluate(focused);
      // A field for a time has a stop each for the hour, the minute, the half of the day and the button for its list.
      if (index !== undefined && index === last) {
        if (++stays < 4) continue;
        problems.push(`${run.name}, ${state}: ${name} does not let the Tab key go on`);
        break;
      }
      last = index;
      stays = 0;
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
    const { errorText } = await page('Page.navigate', { url: `${origin}/?case=${kind}&run=${encodeURIComponent(run.name)}#/control/${section}` });
    if (errorText) throw new Error(`${run.name}, ${section}: the page did not load, ${errorText}`);
    const loaded = () => location.search.length > 1 && document.querySelector('.control-main .panel') && !document.querySelector('.loading');
    await until(`${run.name} ${section}`, () => evaluate(loaded).catch(() => false), 30_000);
    await evaluate(() => document.fonts.ready.then(() => undefined));
  };
  const close = () => call('Target.disposeBrowserContext', { browserContextId });

  await page('Page.enable');
  await page('Emulation.setFocusEmulationEnabled', { enabled: true });
  await page('Emulation.setDeviceMetricsOverride', { width: run.width, height: run.height, deviceScaleFactor: 1, mobile: false });
  await page('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: run.scheme }] });
  await page('Page.setFontSizes', { fontSizes: { standard: run.font } });
  const style = `addEventListener('DOMContentLoaded', () => { document.documentElement.style.fontSize = ${JSON.stringify(run.zoom ?? '')}; });`;
  await page('Page.addScriptToEvaluateOnNewDocument', { source: `(${standIns})(${JSON.stringify(run.language)}); ${style}` });
  return { problems, page, evaluate, click, key, look, walk, open, close };
}

async function check(call, run) {
  const { problems, evaluate, click, key, look, walk, open, close } = await prepare(call, run);
  const errors = (count) => until(`${count} errors`, () => evaluate((wanted) => document.querySelectorAll('.tray [role=alert]').length === wanted, count));
  const refuse = async (index, count) => {
    await click('.entries .button-danger', index);
    await click('.dialog .button-danger-solid');
    await errors(count);
  };

  for (const section of SECTIONS) {
    await open(section);
    const size = await evaluate(() => [innerWidth, parseFloat(getComputedStyle(document.documentElement).fontSize)].join());
    const expected = [run.width, run.zoom ? 32 : run.font].join();
    if (size !== expected) throw new Error(`${run.name}: width and text size are ${size} instead of ${expected}`);
    await look(section);
    await walk(section);
    if (section === 'routines') {
      // The first button that opens something edits the routine, the last one shows its history.
      const row = '.entry:first-child .entry-actions [aria-expanded]';
      await click(row);
      await until('the form to edit', () => evaluate(() => document.querySelector('.entry .card input[type=time]') !== null));
      await look(`${section} edit`);
      await walk(`${section} edit`);
      // Cancelled, nothing is saved: the form closes and the focus stays on its button.
      await click(row);
      const left = () => evaluate((which) => document.querySelector('.entry .card') === null && document.activeElement === document.querySelector(which), row);
      await until('the form closed with the focus on its button', left);
      await click(row, -1);
      await until('the history', () => evaluate(() => document.querySelector('.entry .run-log') !== null));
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
    if (section === 'compute') {
      // The consent with its preview, and the log.
      const provider = '.entry:has(.provider-people)';
      await click(`${provider} .actions [aria-expanded]`, -1);
      await look(`${section} preview form`);
      await click(`${provider} .card .button-primary`);
      await until('the preview', () => evaluate(() => document.querySelector('.provider-preview') !== null));
      await click('.group:has(.provider-people) .panel > .actions > [aria-expanded]');
      await until('the log', () => evaluate((texts) => texts.every((text) => document.body.innerText.includes(text)), ['provider.example', '(503)']));
      await look(`${section} consent and log`);
      await walk(`${section} consent and log`);
      await open(section, 'again');
    }
    if (section === 'approvals') {
      const ready = (selector) => until(`${run.name} ${selector}`, () => evaluate((which) => document.querySelector(which) !== null, selector));
      const inside = () => evaluate(() => document.activeElement.closest('.approval') !== null);
      // Only a no, then two requests in detail with a yes each that the core does not confirm.
      await click('.entry-actions [aria-expanded]', 2);
      await look(`${section} no only`);
      for (const [index, count] of [[0, 1], [1, 2]]) {
        await click('.entry-actions [aria-expanded]', index);
        await look(`${section} details ${count}`);
        if (count === 1) await walk(`${section} details`);
        await ready('.approval .button-primary[aria-disabled=false]');
        await click('.approval .button-primary');
        await errors(count);
        await until('the end of the decision', () => evaluate(() => document.querySelector('.approval .button-primary') === null));
        if (!(await inside())) problems.push(`${run.name}, ${section}: the focus left the details after a yes without an answer`);
        await look(`${section} unclear ${count}`);
      }
      // The way back to a decision takes a press of its own.
      await ready('.approval .actions .button[aria-disabled=false]');
      await click('.approval .actions .button', 0);
      await ready('.approval .button-primary');
      if (!(await inside())) problems.push(`${run.name}, ${section}: the focus left the details for a new decision`);
      await look(`${section} decide anew`);
      await walk(`${section} two unclear`);
      // Both warnings stay in view in another section.
      await evaluate(() => void (location.hash = '#/control/people'));
      await until('the other section', () => evaluate(() => document.querySelector('.approval') === null && document.querySelector('.approval-notice') !== null));
      await errors(2);
      await look(`${section} unclear elsewhere`);
      await walk(`${section} unclear elsewhere`);
    } else {
      // Asks before something is gone, then the core refuses with a long reason.
      await click('.entries .button-danger');
      await look(`${section} question`);
      await walk(`${section} question`);
      await click('.dialog .button-danger-solid');
      await errors(1);
      await look(`${section} error`);
    }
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

  // The face view, asleep and with the longest captions.
  await evaluate(() => void (location.hash = '#/'));
  await until('the face view', () => evaluate(() => document.querySelector('.stage').checkVisibility()));
  await look('face');
  await walk('face');
  await click('.button-wake');
  await until('connected', () => evaluate(() => document.querySelector('.stage-controls [aria-pressed]') !== null));
  await evaluate((text) => {
    for (const type of ['heard', 'says']) window.channel.onmessage({ data: JSON.stringify({ label: 'rtvi-ai', type: 'server-message', data: { type, text } }) });
  }, TEXT);
  await until('the captions', () => evaluate((text) => document.querySelector('.captions')?.innerText.split(text).length === 3, TEXT));
  await look('face with captions');
  await walk('face with captions');
  const moved = await evaluate(() => {
    const stage = document.querySelector('.stage');
    stage.scrollLeft = 500;
    return stage.scrollLeft;
  });
  if (moved) problems.push(`${run.name}, face: the view can be moved ${moved} px aside`);

  // The bar with the button to mute, which is there while Pebbo is awake.
  await evaluate(() => void (location.hash = '#/control/people'));
  await until('the button to mute', () => evaluate(() => document.querySelector('.rail-mute') !== null));
  await look('awake');
  await walk('awake');

  // The entry behind an open question disappears on a refresh. Afterwards the focus is on the next one.
  await open('devices', 'vanish');
  await click('.entries .button-danger');
  removed.add(run.name);
  // The bodies are the first list. The phones and their open codes below have entries of their own.
  await until('the refresh', () => evaluate(() => document.querySelector('.entries').querySelectorAll('.entry').length === 1));
  await key('Escape', 27);
  const place = () => evaluate(() => document.activeElement.matches('.entry') && document.activeElement.querySelector('.entry-title').innerText);
  await until(`${run.name}: the focus on the next entry`, async () => String(await place()).startsWith('Test'));
  await close();
  return problems;
}

/**
 * Presses the first button below the open menu, with a mouse and with a finger.
 * Whatever moves between pressing and letting go takes the click away from it. The Tab key then
 * closes the menu as soon as it leaves the bar.
 */
async function checkPointer(call, run) {
  const { problems, page, evaluate, key, open, close } = await prepare(call, run);
  await page('Emulation.setTouchEmulationEnabled', { enabled: true });
  const press = async (kind, { x, y }) => {
    const mouse = (type, buttons) => page('Input.dispatchMouseEvent', { type, x, y, button: 'left', buttons, clickCount: 1, pointerType: 'mouse' });
    if (kind === 'mouse') {
      await page('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
      await mouse('mousePressed', 1);
    } else await page('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
    await sleep(80);
    if (kind === 'mouse') await mouse('mouseReleased', 0);
    else await page('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  };
  const expanded = () => evaluate(() => document.querySelector('.rail-menu').ariaExpanded === 'true');
  for (const section of ['people', 'devices']) {
    // Another case for each, so that the page is loaded again.
    for (const kind of ['mouse', 'touch']) {
      const say = (problem) => problems.push(`${run.name}, ${section}, ${kind}: ${problem}`);
      await open(section, kind);
      await press(kind, await evaluate(() => {
        const box = document.querySelector('.rail-menu').getBoundingClientRect();
        return { x: box.left + box.width / 2, y: box.top + box.height / 2 };
      }));
      await until('the menu opens', expanded);
      const target = await evaluate(nextToMenu);
      if (!target) {
        say('nothing can be seen below the open menu');
        continue;
      }
      await press(kind, target);
      const hit = await until('a click', () => evaluate(() => window.pressed.clicks.length > 0), 1000).catch(() => false);
      const { right, top } = await evaluate(() => {
        const { target: wanted, clicks } = window.pressed;
        const box = wanted.getBoundingClientRect();
        return { right: clicks.length === 1 && wanted.contains(clicks[0]), top: box.top + box.height / 2 };
      });
      if (!right) say(`“${target.name}” ${hit ? 'lost the click to something else' : 'got no click'}, it moved from ${Math.round(target.y)} to ${Math.round(top)} px`);
      // A finger goes on forwards, a mouse backwards, which may lead into the menu.
      await key('Tab', 9, kind === 'mouse' ? 8 : 0);
      const { index, name, problem } = await evaluate(focused);
      if (problem) say(`after Tab, ${name} ${problem}`);
      const inBar = await evaluate(() => document.activeElement.closest('.rail') !== null);
      if (index !== undefined && (await expanded()) !== inBar) say(`after Tab to ${name}, the menu is ${inBar ? 'closed' : 'still open'}`);
    }
  }
  await close();
  return problems;
}

/** The browser reaches nothing else on this computer, not even a service that is there. */
async function checkIsolation(call) {
  let reached = 0;
  const other = http.createServer((_, response) => {
    reached++;
    response.end();
  });
  other.on('upgrade', (_, socket) => {
    reached++;
    socket.destroy();
  });
  const host = `127.0.0.1:${await listen(other)}`;
  const { evaluate, open, close } = await prepare(call, RUNS[0]);
  try {
    await open('people');
    await evaluate(async (address) => {
      await fetch(`http://${address}/`, { mode: 'no-cors' }).catch(() => undefined);
      await new Promise((done) => (new WebSocket(`ws://${address}/`).onclose = done));
    }, host);
  } finally {
    other.close();
    other.closeAllConnections();
  }
  await close();
  const asked = [`http://${host}/`, host].filter((url) => refused.delete(url)).length;
  if (reached || asked !== 2) throw new Error(`The browser is not isolated: ${reached} requests got through, ${asked} of 2 were refused.`);
}

let profile;
let browser;
let exited;
let call;
let stop;
const stopped = new Promise((_, failed) => (stop = failed));
stopped.catch(() => undefined);
for (const signal of ['SIGINT', 'SIGTERM']) process.once(signal, () => stop(new Error(`Stopped by ${signal}.`)));

async function main() {
  origin = `http://127.0.0.1:${await listen(server)}`;
  profile = mkdtempSync(join(tmpdir(), 'pebbo-layout-'));
  browser = launch(resolve(profile));
  exited = new Promise((done) => {
    browser.once('error', (error) => done(`could not start: ${error.message}`));
    browser.once('exit', (code, signal) => done(`ended with ${signal ?? code}`));
  });
  void exited.then((how) => stop(new Error(`The browser ${how}.`)));
  call = await connect(profile, stop);
  const { product } = await call('Browser.getVersion');
  await checkIsolation(call);
  const results = await Promise.all([...RUNS.map((run) => check(call, run)), ...POINTER_RUNS.map((run) => checkPointer(call, run))]);
  const problems = [...results.flat(), ...[...refused].map((url) => `The browser asked for ${url}`)];
  for (const problem of problems) console.log(problem);
  console.log(`${product}: ${results.length} runs, ${problems.length} problems`);
  process.exitCode = problems.length ? 1 : 0;
}

try {
  await Promise.race([main(), stopped]);
} catch (error) {
  console.error(error);
  process.exitCode = 1;
}
// Whatever happened, nothing of it stays: first the browser, then the server and the profile.
if (browser) {
  // On a busy computer the end takes a while, and until then its files cannot be removed.
  call?.('Browser.close').catch(() => undefined);
  await Promise.race([exited, sleep(call ? 10_000 : 0)]);
  browser.kill();
  await Promise.race([exited, sleep(20_000)]);
}
server.close();
server.closeAllConnections();
if (profile) {
  try {
    rmSync(profile, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
  } catch (error) {
    console.error(`The profile ${profile} is still there: ${error.message}`);
    process.exitCode = 1;
  }
}
process.exit();
