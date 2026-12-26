/**
 * Client for the core's phone app API (`/api/app/`, see core/src/pebbo/phones.py).
 *
 * It talks only to the Pebbo it was paired with. `fetch` is passed in: the way of the pairing, which
 * goes there directly or over the relay (src/relay/way.ts), or a test's own.
 */
import type {
  AcknowledgeRequest,
  AppApproval,
  AppListEntry,
  AppMemory,
  AppNotification,
  AppReminder,
  AppRoutine,
  ApprovalDecision,
  AwayChange,
  ChatRequest,
  ChatResponse,
  DeliverySettingsChange,
  DeliveryView,
  ListEntryChange,
  MeResponse,
  MemoryChange,
  PairResponse,
  RoutineStatusChange,
} from '@pebbo/contracts';
import { ACKNOWLEDGE_LIMIT } from '@pebbo/contracts';
import type { ChatMessage } from '../chat';
import { AppError, errorCode, neverSent, type ErrorCode } from '../errors';
import { voiceCalls } from './voice';

export type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

const TIMEOUT_MS = 15_000;
// Pebbo thinks and acts before it answers, which can take a while on a small computer.
const CHAT_TIMEOUT_MS = 90_000;
// With a yes, the core reads the devices again, connects and runs the call before it answers.
const DECISION_TIMEOUT_MS = 45_000;

/** The core answered with an error, or not at all. */
export class ApiError extends AppError {
  constructor(
    code: ErrorCode,
    /** The HTTP status, or 0 if there was no usable answer. */
    readonly status: number,
  ) {
    super(code);
    this.name = 'ApiError';
  }
}

function codeOf(status: number): ErrorCode {
  if (status === 401) return 'unpaired';
  return status === 503 ? 'unavailable' : 'failed';
}

async function call<T>(
  fetchImpl: Fetch,
  url: string,
  init: RequestInit,
  timeoutMs: number = TIMEOUT_MS,
): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  // The time limit covers the whole answer: `fetch` returns as soon as the answer begins.
  try {
    let response: Response;
    try {
      // A Pebbo never redirects, so the app talks only to the address it was paired with.
      response = await fetchImpl(url, { ...init, redirect: 'error', signal: controller.signal });
    } catch (error) {
      // The way over the relay knows more about what went wrong (src/relay/way.ts).
      if (error instanceof AppError) throw error;
      throw new ApiError(controller.signal.aborted ? 'timeout' : 'offline', 0);
    }
    if (response.redirected) throw new ApiError('failed', 0);
    if (!response.ok) throw new ApiError(codeOf(response.status), response.status);
    if (response.status === 204) return undefined as T;
    try {
      return (await response.json()) as T;
    } catch {
      // Without a timeout, something else than a Pebbo answers here, for example a router's web page.
      throw new ApiError(controller.signal.aborted ? 'timeout' : 'failed', 0);
    }
  } finally {
    clearTimeout(timer);
  }
}

function json(method: string, body?: unknown, headers: Record<string, string> = {}): RequestInit {
  return body === undefined
    ? { method, headers }
    : { method, headers: { ...headers, 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

/** Exchange a pairing code once for this phone's own token. */
export async function pair(fetchImpl: Fetch, address: string, code: string, name: string): Promise<PairResponse> {
  try {
    return await call<PairResponse>(fetchImpl, `${address}/api/app/pair`, json('POST', { code, name }));
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) throw new ApiError('code', 404);
    // No usable answer, for example because the connection broke off after the core took the code.
    if (error instanceof ApiError && error.status === 0) throw new ApiError('pairingLost', 0);
    throw error;
  }
}

/** A core from before these routes does not know them. It is there, but has to be updated. */
function outdated(error: unknown): never {
  throw error instanceof ApiError && error.status === 404 ? new ApiError('outdated', 404) : error;
}

/** An older core wants another body for this. It then closes nothing, and neither does the app by another way. */
function notAcknowledged(error: unknown): never {
  throw error instanceof ApiError && [404, 405, 422].includes(error.status) ? new ApiError('outdated', error.status) : error;
}

/** The core does not know what became of the message, and did not carry it out again. */
function unclear(error: unknown): never {
  throw error instanceof ApiError && error.status === 409 ? new ApiError('unclear', 409) : error;
}

/** Why the core did not carry out a decision about an entry it had listed. */
function notDecided(error: unknown): never {
  const status = error instanceof ApiError ? error.status : 0;
  if (status === 403) throw new ApiError('notAllowed', status);
  throw status === 404 || status === 409 ? new ApiError('changed', status) : error;
}

export interface ClientOptions {
  address: string;
  token: string;
  fetch: Fetch;
}

export type AppClient = ReturnType<typeof createClient>;

/** What the screens ask for a person. The demo has its own (src/demo/client.ts), without a core behind it. */
export type DataClient = Omit<AppClient, 'me' | 'unpair' | 'relay'>;

/** The API for a paired phone. Every request carries the phone's token. */
export function createClient({ address, token, fetch: fetchImpl }: ClientOptions) {
  const auth = { Authorization: `Bearer ${token}` };
  const request = <T>(method: string, path: string, body?: unknown, timeoutMs?: number) =>
    call<T>(fetchImpl, `${address}/api/app${path}`, json(method, body, auth), timeoutMs);
  // An entry that is already gone is what the person wanted, so deleting it twice is no error.
  const remove = (path: string, body?: unknown) =>
    request<void>('DELETE', path, body).catch((error: unknown) => {
      if (!(error instanceof ApiError && error.status === 404)) throw error;
    });

  const me = () => request<MeResponse>('GET', '/me');
  /** The `chat_count` the core said last, 0 if it is too old to say. Not asked for yet if undefined. */
  let counted: number | undefined;
  /**
   * The messages that got no answer: the count before their first attempt, and whether nobody knows what
   * became of one of the attempts. As long as the chat, which lives in the memory of the session as well.
   */
  const unanswered = new Map<string, { before: number; unsure: boolean }>();

  return {
    me,
    unpair: () => request<void>('DELETE', '/me'),
    /** The way to this Pebbo from elsewhere, or null while the owner offers none. Only at home. */
    relay: () => request<unknown>('GET', '/relay').catch(outdated),
    reminders: () => request<AppReminder[]>('GET', '/reminders'),
    cancelReminder: (id: number) => remove(`/reminders/${id}`),
    memories: () => request<AppMemory[]>('GET', '/memories'),
    deleteMemory: (id: number) => remove(`/memories/${id}`),
    /** Counts only for the fact as it was shown. */
    changeMemory: ({ id, version = '' }: AppMemory, text: string) =>
      request<void>('PUT', `/memories/${id}`, { text, version } satisfies MemoryChange).catch(notDecided),
    /** Carried out at most once for each id, however often it is called with it (decision 200). */
    chat: async ({ id, text }: Pick<ChatMessage, 'id' | 'text'>) => {
      const unsure = unanswered.get(id)?.unsure ?? false;
      if (counted === undefined || unsure) {
        const { chat_count } = await me();
        // An older core would take it for a new message and could do it twice.
        if (unsure && chat_count === undefined) throw new ApiError('unclear', 0);
        counted = chat_count ?? 0;
      }
      const before = unanswered.get(id)?.before ?? counted;
      const message: ChatRequest = { text, message_id: id, ...(unsure && { repeated_after: before }) };
      unanswered.set(id, { before, unsure: true });
      try {
        const reply = await request<ChatResponse>('POST', '/chat', message, CHAT_TIMEOUT_MS);
        unanswered.delete(id);
        counted = reply.chat_count ?? 0;
        return reply;
      } catch (error) {
        if (neverSent(errorCode(error))) unanswered.set(id, { before, unsure });
        return unclear(error);
      }
    },
    notifications: () => request<AppNotification[]>('GET', '/notifications'),
    acknowledge: async (ids: number[]) => {
      // The core takes a limited number at once. If a part fails, the rest stays in the
      // outbox and comes back with the next question.
      for (let start = 0; start < ids.length; start += ACKNOWLEDGE_LIMIT) {
        const part = { ids: ids.slice(start, start + ACKNOWLEDGE_LIMIT) } satisfies AcknowledgeRequest;
        await request<void>('POST', '/notifications/ack', part).catch(notAcknowledged);
      }
    },
    /** In the order of the core. */
    approvals: async () => {
      const listed = await request<AppApproval[]>('GET', '/approvals').catch(outdated);
      if (!Array.isArray(listed)) throw new ApiError('failed', 0);
      return listed;
    },
    /** Sent once, never again by itself: after an error without an answer nobody knows whether it counted. */
    decide: async (id: number, approve: boolean) => {
      const decision = { approve } satisfies ApprovalDecision;
      const decided = await request<AppApproval>('POST', `/approvals/${id}`, decision, DECISION_TIMEOUT_MS);
      if (decided?.id !== id) throw new ApiError('failed', 0);
      return decided;
    },
    routines: async () => {
      const listed = await request<AppRoutine[]>('GET', '/routines').catch(outdated);
      if (!Array.isArray(listed)) throw new ApiError('failed', 0);
      return listed;
    },
    /** Counts only for the version that was shown, like the removal. */
    setRoutine: async ({ id, version }: AppRoutine, status: RoutineStatusChange['status']) => {
      const change = { status, version } satisfies RoutineStatusChange;
      const changed = await request<AppRoutine>('POST', `/routines/${id}/status`, change).catch(notDecided);
      if (changed?.id !== id) throw new ApiError('failed', 0);
      return changed;
    },
    deleteRoutine: ({ id, version }: AppRoutine) =>
      remove(`/routines/${id}?version=${encodeURIComponent(version)}`).catch(notDecided),
    lists: async () => {
      const listed = await request<AppListEntry[]>('GET', '/lists').catch(outdated);
      if (!Array.isArray(listed)) throw new ApiError('failed', 0);
      return listed;
    },
    /** Counts only for the entry as it was shown, like the removal. */
    changeListEntry: ({ id, version }: AppListEntry, change: Omit<ListEntryChange, 'version'>) =>
      request<AppListEntry>('PUT', `/lists/${id}`, { ...change, version } satisfies ListEntryChange).catch(notDecided),
    // In the body and not in the address, which has no place for it over the relay.
    removeListEntry: ({ id, version }: AppListEntry) => remove(`/lists/${id}`, { version }).catch(notDecided),
    delivery: () => request<DeliveryView>('GET', '/delivery').catch(outdated),
    changeDelivery: (change: DeliverySettingsChange) =>
      request<DeliveryView>('PUT', '/delivery/settings', change).catch(outdated),
    setAway: (change: AwayChange) => request<DeliveryView>('PUT', '/delivery/away', change).catch(outdated),
    ...voiceCalls(request, outdated),
  };
}
