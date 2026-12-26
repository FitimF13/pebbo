/**
 * A phone for the screen tests: the whole app on react-native-web, with a synthetic Pebbo behind
 * `fetch`, stores in memory and stand-ins for the native parts. Import it before the app.
 */
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { AccessibilityInfo, Alert, Linking, type AlertButton } from 'react-native';
import { afterEach, expect, vi } from 'vitest';
import type { AppApproval, AppListEntry, AppMemory, AppNotification, AppReminder, AppRoutine, ChatRequest, DeliveryView, ListEntryChange, RelayAccess } from '@pebbo/contracts';
import { App, type Services } from '../App';
import type { ValueStore } from '../storage';
import { random } from './relay';
import { FakeVoice } from './voice';

const native = vi.hoisted(() => ({
  locales: [{ languageTag: 'de-CH', languageCode: 'de' }] as { languageTag: string; languageCode: string }[],
  localeListeners: new Set<() => void>(),
  vibrations: [] as string[],
}));

vi.mock('expo-localization', async () => {
  const { useSyncExternalStore } = await import('react');
  return {
    useLocales: () =>
      useSyncExternalStore(
        (listener) => {
          native.localeListeners.add(listener);
          return () => native.localeListeners.delete(listener);
        },
        () => native.locales,
      ),
  };
});
vi.mock('expo-haptics', () => ({
  impactAsync: async () => undefined,
  notificationAsync: async (type: string) => void native.vibrations.push(type),
  ImpactFeedbackStyle: { Light: 'light' },
  NotificationFeedbackType: { Success: 'success', Warning: 'warning', Error: 'error' },
}));
// The ids of the messages. For the relay's random numbers the tests have their own source.
vi.mock('expo', () => ({ uuid: { v4: () => crypto.randomUUID() } }));
vi.mock('expo-secure-store', () => ({ WHEN_UNLOCKED_THIS_DEVICE_ONLY: 6 }));
vi.mock('expo-status-bar', () => ({ StatusBar: () => null }));
// The native tab bar exists only on phones. The same navigator drawn by React Navigation stands in for it.
vi.mock('@react-navigation/bottom-tabs/unstable', async () => {
  const { createBottomTabNavigator } = await import('@react-navigation/bottom-tabs');
  const { createElement } = await import('react');
  return {
    createNativeBottomTabNavigator: () => {
      const { Navigator, Screen } = createBottomTabNavigator();
      return {
        Navigator: (props: { children: { props: { options: object } }[] }) =>
          createElement(
            Navigator as never,
            { screenOptions: { animation: 'none', lazy: false } } as never,
            ...props.children.map((child) =>
              createElement(Screen as never, {
                ...child.props,
                options: { ...child.props.options, tabBarIcon: () => null },
              } as never),
            ),
          ),
        Screen: () => null,
      };
    },
  };
});

// jsdom lays nothing out, so there is no size to observe.
vi.stubGlobal(
  'ResizeObserver',
  class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
);

/** Change the phone's language, as its settings would while the app is open. */
export function setPhoneLanguage(...tags: string[]): void {
  act(() => {
    native.locales = tags.map((languageTag) => ({ languageTag, languageCode: languageTag.split('-')[0] ?? '' }));
    native.localeListeners.forEach((listener) => listener());
  });
}

/** Put the app into the background, or bring it back. */
export function setInBackground(hidden: boolean): void {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => (hidden ? 'hidden' : 'visible') });
  act(() => void document.dispatchEvent(new Event('visibilitychange')));
}

export type MemoryStore = ValueStore & { value: string | null };

export function memoryStore(value: string | null = null): MemoryStore {
  const store = {
    value,
    load: async () => store.value,
    save: async (next: string) => {
      store.value = next;
    },
    clear: async () => {
      store.value = null;
    },
  };
  return store;
}

export const ADDRESS = 'http://192.168.1.20:8100';
const PERSON = { id: 2, name: 'Sara', role: 'adult' };
/** A routine as the core lists it. */
export function routine(id: number, changes: Partial<AppRoutine> = {}): AppRoutine {
  return {
    id,
    version: `v${id}`,
    name: 'Guten Morgen',
    description: 'Jeden Tag um 07:00 sage ich «Guten Morgen».',
    person: { id: PERSON.id, name: PERSON.name },
    status: 'active',
    resume: 'allowed',
    last_run: null,
    ...changes,
  };
}

/** An entry of a list as the core lists it. */
export function listEntry(id: number, changes: Partial<AppListEntry> = {}): AppListEntry {
  return { id, version: `v${id}`, kind: 'list', list: 'Einkauf', text: 'Milch', due: null, done: false, source: 'voice', created_at: 0, ...changes };
}

export const CREDENTIALS = { address: ADDRESS, token: 'tok', phoneId: 7, phoneName: 'Testhandy', person: PERSON };

/** A request as the core sends it: Jonas asked by voice to unlock the front door, and Sara decides. */
export function approval(id: number, changes: Partial<AppApproval> = {}): AppApproval {
  const jonas = { id: 3, name: 'Jonas' };
  const waits = (changes.status ?? 'pending') === 'pending';
  return {
    id,
    tool: 'zuhause_HassTurnOff',
    source: 'mcp:zuhause',
    arguments: waits ? { name: 'Haustür' } : {},
    targets: [{ name: 'Haustür', domain: 'lock', area: 'Flur', kind: '' }],
    policy: 'owner',
    reason: 'guarded device',
    origin: 'voice',
    actor: jonas,
    requester: jonas,
    approver: { id: PERSON.id, name: PERSON.name },
    status: 'pending',
    outcome: '',
    created_at: 1_800_000_000,
    expires_at: 1_800_000_300,
    decided_at: waits ? null : 1_800_000_100,
    can_approve: waits,
    can_deny: waits,
    ...changes,
  };
}

/** Rejects when the app gives up on a request, as `fetch` does. */
function givenUp(signal: AbortSignal | null | undefined): Promise<never> {
  return new Promise((_, reject) => signal?.addEventListener('abort', () => reject(new TypeError('Aborted'))));
}

/** How the core refuses a phone. */
const REFUSED = { status: 401, headers: { 'WWW-Authenticate': 'Bearer' } };

/** A synthetic Pebbo. Change its fields to change what it answers. */
export class FakePebbo {
  reminders: AppReminder[] = [];
  memories: AppMemory[] = [];
  notifications: AppNotification[] = [];
  /** `undefined` is a core from before routines reached the phone. */
  routines: AppRoutine[] | undefined = [];
  /** `undefined` is a core from before lists. */
  entries: AppListEntry[] | undefined = [];
  /** The bodies of the changes to lists, without the version. */
  entryChanges: object[] = [];
  /** A core from before the outbox. It wants a time and refuses entries. */
  beforeOutbox = false;
  /** What it calls itself. `undefined` is a core that does not say. */
  instance: string | undefined;
  /** In the order of the core. `undefined` is a core from before approvals reached the phone. */
  approvals: AppApproval[] | undefined = [];
  /** Whether the list of approvals gets an answer. */
  lists = true;
  /** Every decision that arrived. */
  decided: [id: number, approve: boolean][] = [];
  /** What a decision is answered with, instead of carrying it out. */
  decision: (() => Response | Promise<Response>) | undefined;
  /** `undefined` is a core from before the delivery settings. */
  delivery: DeliveryView | undefined = {
    settings: {
      speak: true,
      quiet: { mode: 'household', start: '22:00', end: '07:00' },
      escalate_seconds: 180,
      away: false,
      away_until: null,
    },
    presence: { place: 'home', signals: [] },
    urgent_reminders: [],
  };
  /** What happens to a change of the delivery settings: stored, stored without an answer, or never arrived. */
  change: 'answered' | 'unanswered' | 'lost' = 'answered';
  /** The bodies of the changes to the delivery settings. */
  changes: object[] = [];
  readonly voice = new FakeVoice();
  /** What each acknowledgement named. */
  acknowledged: number[][] = [];
  offline = false;
  /** What it tells a phone at home about its relay. `null` while the owner has none switched on. */
  relay: RelayAccess | null = null;
  /** The token the next pairing gets. */
  token = 'tok';
  /** Every request waits for this, unless the app gives up on it first. */
  gate: Promise<void> | undefined;
  /** Answer every request with this status. */
  status: number | undefined;
  calls: string[] = [];
  /** Every token that arrived here. */
  readonly tokens = new Set<string>();

  constructor(readonly address: string = ADDRESS) {}

  /** The tokens of phones that were unpaired. Like the core, it refuses them from then on. */
  private readonly revoked = new Set<string>();
  /** Whether it carries out a message once. `false` is a core from before the ids. */
  chatOnce = true;
  /** How many messages this phone sent. */
  chatCount = 3;
  /** The body of every chat message that arrived. */
  messages: ChatRequest[] = [];
  chat: (text: string) => object | Promise<object> = (text) => ({ answer: `Echo: ${text}`, emotion: 'happy', actions: [] });

  fetch: Services['fetch'] = async (url, init) => {
    const method = init?.method ?? 'GET';
    const path = url.replace(`${this.address}/api/app`, '');
    this.calls.push(`${method} ${path}`);
    const token = new Headers(init?.headers).get('Authorization') ?? '';
    if (token) this.tokens.add(token.replace('Bearer ', ''));
    const refused = this.revoked.has(token) || (!token && path !== '/pair');
    await (this.gate && Promise.race([this.gate, givenUp(init?.signal)]));
    if (this.offline) throw new TypeError('Network request failed');
    if (this.status) return Response.json({ detail: 'Eine Meldung vom Core.' }, this.status === 401 ? REFUSED : { status: this.status });
    if (refused) return Response.json({ detail: 'Dieses Handy ist nicht gekoppelt.' }, REFUSED);
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, string>) : {};
    if (path.startsWith('/voice')) return this.voice.answer(method, path, body);
    const done = new Response(null, { status: 204 });
    const id = Number.parseInt(path.split('/')[2] ?? '', 10);
    const unknownRoute = () => Response.json({ detail: 'Not Found' }, { status: 404 });
    switch (`${method} ${path.replace(/\/\d+(\/status)?(\?.*)?$/, '')}`) {
      case 'POST /pair':
        return body.code === '042817'
          ? Response.json({ token: this.token, phone: { id: 7, name: body.name }, person: PERSON })
          : Response.json({ detail: 'Falscher Code.' }, { status: 404 });
      case 'DELETE /me':
        this.revoked.add(token);
        return done;
      case 'GET /me':
        return Response.json({ person: PERSON, phone: { id: 7, name: 'Testhandy' }, version: '9.8.7', instance: this.instance, ...this.count() });
      case 'GET /relay':
        return Response.json(this.relay);
      case 'GET /reminders':
        return Response.json(this.reminders);
      case 'DELETE /reminders':
        this.reminders = this.reminders.filter((reminder) => reminder.id !== id);
        return done;
      case 'GET /memories':
        return Response.json(this.memories);
      case 'PUT /memories': {
        const found = this.memories.find((memory) => memory.id === id);
        if (!found) return Response.json({ detail: 'Weg.' }, { status: 404 });
        if (found.version !== body.version) return Response.json({ detail: 'Geändert.' }, { status: 409 });
        const next = { ...found, text: body.text ?? '', version: `${body.version}+` };
        this.memories = this.memories.map((memory) => (memory.id === id ? next : memory));
        return done;
      }
      case 'DELETE /memories':
        this.memories = this.memories.filter((memory) => memory.id !== id);
        return done;
      case 'GET /notifications':
        return Response.json(this.notifications);
      case 'GET /routines':
        return this.routines ? Response.json(this.routines) : unknownRoute();
      case 'POST /notifications/ack': {
        if (this.beforeOutbox) return Response.json({ detail: [] }, { status: 422 });
        // Like the core: only the named entries are closed.
        const ids = (JSON.parse(String(init?.body)) as { ids: number[] }).ids;
        this.acknowledged.push(ids);
        this.notifications = this.notifications.filter((notification) => !ids.includes(notification.id));
        return done;
      }
      case 'GET /approvals':
        if (!this.lists) throw new TypeError('Network request failed');
        return this.approvals ? Response.json(this.approvals) : unknownRoute();
      case 'POST /approvals': {
        const approve = (JSON.parse(String(init?.body)) as { approve: boolean }).approve;
        this.decided.push([id, approve]);
        return this.decision ? this.decision() : this.carryOut(id, approve);
      }
      case 'GET /delivery':
        return this.delivery ? Response.json(this.delivery) : unknownRoute();
      case 'PUT /delivery/settings':
      case 'PUT /delivery/away': {
        if (!this.delivery) return unknownRoute();
        const { minutes, ...change } = JSON.parse(String(init?.body)) as { minutes?: number };
        if (this.change === 'lost') throw new TypeError('Network request failed');
        this.changes.push({ ...change, ...(minutes ? { minutes } : {}) });
        const until = path.endsWith('away') ? { away_until: minutes ? Date.now() / 1000 + minutes * 60 : null } : {};
        this.delivery = { ...this.delivery, settings: { ...this.delivery.settings, ...change, ...until } };
        if (this.change === 'unanswered') throw new TypeError('Network request failed');
        return Response.json(this.delivery);
      }
      case 'POST /routines': {
        const { status, version } = body as Pick<AppRoutine, 'version'> & { status: 'active' | 'paused' };
        return this.changeRoutine(id, version, (found) => ({ ...found, status, version: `${version}+` }));
      }
      case 'DELETE /routines':
        return this.changeRoutine(id, new URLSearchParams(path.split('?')[1]).get('version'), () => undefined);
      case 'GET /lists':
        return this.entries ? Response.json(this.entries) : unknownRoute();
      case 'PUT /lists':
      case 'DELETE /lists': {
        const { version, ...change } = JSON.parse(String(init?.body)) as ListEntryChange;
        const found = this.entries?.find((entry) => entry.id === id);
        if (!found) return Response.json({ detail: 'Weg.' }, { status: 404 });
        if (found.version !== version) return Response.json({ detail: 'Geändert.' }, { status: 409 });
        const next = method === 'PUT' ? { ...found, ...change, version: `${version}+` } : undefined;
        if (next) this.entryChanges.push(change);
        this.entries = this.entries?.flatMap((entry) => (entry.id === id ? (next ?? []) : entry));
        return next ? Response.json(next) : done;
      }
      case 'POST /chat': {
        const message = JSON.parse(String(init?.body)) as ChatRequest;
        if (!this.messages.some((known) => known.message_id === message.message_id)) this.chatCount += 1;
        this.messages.push(message);
        const reply = await this.chat(body.text ?? '');
        return reply instanceof Response ? reply : Response.json({ ...reply, ...this.count() });
      }
      default:
        return done;
    }
  };

  private count() {
    return this.chatOnce ? { chat_count: this.chatCount } : {};
  }

  /** Like the core: only the version that was shown is changed or deleted. */
  private changeRoutine(id: number, version: string | null, change: (found: AppRoutine) => AppRoutine | undefined): Response {
    const found = this.routines?.find((entry) => entry.id === id);
    if (!found) return Response.json({ detail: 'Weg.' }, { status: 404 });
    if (found.version !== version) return Response.json({ detail: 'Geändert.' }, { status: 409 });
    const next = change(found);
    this.routines = this.routines?.flatMap((entry) => (entry.id === id ? (next ?? []) : entry));
    return next ? Response.json(next) : new Response(null, { status: 204 });
  }

  /** Like the core: a request is decided once, and its arguments are gone afterwards. */
  carryOut(id: number, approve: boolean): Response {
    const found = this.approvals?.find((entry) => entry.id === id);
    if (!found) return Response.json({ detail: 'Diese Freigabe gibt es nicht.' }, { status: 404 });
    if (found.status !== 'pending') return Response.json({ detail: 'Nicht mehr offen.' }, { status: 409 });
    const own = found.requester.id === PERSON.id && found.approver.id !== PERSON.id;
    const status = approve ? 'done' : own ? 'revoked' : 'denied';
    const ended = approval(id, { ...found, status, arguments: {}, decided_at: 1_800_000_100, can_approve: false, can_deny: false });
    this.approvals = this.approvals?.map((entry) => (entry.id === id ? ended : entry));
    return Response.json(ended);
  }
}

/** A gate for `FakePebbo.gate`, or an answer that arrives when the test says so. */
export function later<T = void>() {
  let arrive: (value: T) => void = () => undefined;
  const promise = new Promise<T>((resolve) => (arrive = resolve));
  return { promise, arrive: (value: T) => act(async () => arrive(value)) };
}

/**
 * Act in the same moment the screen shows a label, before anything else runs. `findBy…` returns a
 * little later, and how much later depends on how busy the computer is.
 */
export function onceShown(label: string, action: () => void): void {
  const observer = new MutationObserver(() => {
    if (!screen.queryByLabelText(label)) return;
    observer.disconnect();
    action();
  });
  observer.observe(document.body, { attributes: true, childList: true, subtree: true });
}

/** Tap a button as soon as it takes a tap. */
export async function tapOnceFree(name: string): Promise<void> {
  await waitFor(() => expect(button(name).getAttribute('aria-disabled')).not.toBe('true'), { timeout: 5000 });
  fireEvent.click(button(name));
}

export const button = (name: string) => screen.getByRole('button', { name });
export const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
/** A tab, with or without a number on it. */
export const tab = (name: string) => new RegExp(`^(\\d+ ?)?${name}`);
export const openTab = (name: string) => fireEvent.click(screen.getByRole('tab', { name: tab(name) }));

/** Let everything that has arrived take effect, before checking that nothing happened. */
export const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));

/** The link in the QR code of the synthetic Pebbo. */
export const QR = 'pebbo://pair?address=http://192.168.1.20:8100&code=042817';

/** What the screen reader was asked to say. */
export const announced: string[] = [];
/** How the phone vibrated for a success, a warning or an error. */
export const vibrations = native.vibrations;
/** The last native dialog. */
export const dialog: { title: string; text: string; buttons: AlertButton[] } = { title: '', text: '', buttons: [] };
let openLink: ((event: { url: string }) => void) | undefined;

/** Tap a button of the last native dialog. */
export async function answerDialog(label: string): Promise<void> {
  const button = dialog.buttons.find((candidate) => candidate.text === label);
  if (!button) throw new Error(`The dialog has no button "${label}".`);
  await act(async () => button.onPress?.());
}

/** Open a link with the app, as the phone's camera does. */
export function openUrl(url: string): void {
  act(() => openLink?.({ url }));
}

export interface PhoneOptions {
  paired?: boolean;
  language?: string | null;
  /** The access in the first place of the phone's storage, the only one of earlier versions. */
  credentials?: MemoryStore;
  /** What is in the other places. */
  others?: MemoryStore[];
  selection?: MemoryStore;
  pebbo?: FakePebbo;
  /** Further Pebbos on the network, by their address. */
  pebbos?: FakePebbo[];
  /** What stands behind the phone's WebSocket. */
  relay?: Pick<Services['relay'], 'open'>;
  /** Real Pebbos in place of the made-up ones. */
  fetch?: Services['fetch'];
  /** Whether the phone starts away from home. */
  away?: boolean;
}

export async function startApp({
  paired = true,
  language = null,
  credentials = memoryStore(paired ? JSON.stringify(CREDENTIALS) : null),
  others = [memoryStore(), memoryStore(), memoryStore()],
  selection = memoryStore(),
  pebbo = new FakePebbo(),
  pebbos = [],
  relay,
  fetch = (url, init) => (pebbos.find(({ address }) => url.startsWith(`${address}/`)) ?? pebbo).fetch(url, init),
  away = false,
}: PhoneOptions = {}) {
  vi.spyOn(AccessibilityInfo, 'announceForAccessibility').mockImplementation((text) => void announced.push(text));
  vi.spyOn(AccessibilityInfo, 'isReduceMotionEnabled').mockResolvedValue(true);
  vi.spyOn(AccessibilityInfo, 'addEventListener').mockReturnValue({ remove: () => undefined } as never);
  vi.spyOn(Alert, 'alert').mockImplementation((title, text, buttons) => {
    Object.assign(dialog, { title, text: text ?? '', buttons: buttons ?? [] });
  });
  vi.spyOn(Linking, 'getInitialURL').mockResolvedValue(null);
  vi.spyOn(Linking, 'addEventListener').mockImplementation(((_: string, listener: typeof openLink) => {
    openLink = listener;
    return { remove: () => (openLink = undefined) };
  }) as never);
  /** Set `home` to false, and the phone reaches no Pebbo directly. */
  const network = { home: !away };
  const services = {
    fetch: (async (url, init) => {
      if (!network.home) throw new TypeError('Network request failed');
      return fetch(url, init);
    }) as Services['fetch'],
    relay: {
      open: (url) => {
        if (!relay) throw new Error('This test has no relay');
        return relay.open(url);
      },
      random,
      now: () => performance.now(),
    } satisfies Services['relay'],
    pairings: [credentials, ...others],
    credentials,
    selection,
    language: memoryStore(language),
  };
  const view = render(<App services={services} />);
  await act(async () => undefined);
  return { pebbo, services, view, network };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  announced.length = 0;
  vibrations.length = 0;
  Reflect.deleteProperty(document, 'visibilityState');
  Object.assign(dialog, { title: '', text: '', buttons: [] });
  native.locales = [{ languageTag: 'de-CH', languageCode: 'de' }];
});
