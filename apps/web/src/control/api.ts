/** Client for the control centre API of the Pebbo core. */

export type Role = 'owner' | 'adult' | 'child' | 'colleague';

export interface Person {
  id: number;
  name: string;
  role: Role;
  voice_enabled: boolean;
  voice_samples: number;
  /** "ask": a voice is stored, but no consent of this person, so it is not used. */
  voice_status: 'on' | 'paused' | 'ask' | 'off';
  /** When and how the person agreed, while that stands. */
  voice_agreed_at: number | null;
  voice_agreed_via: 'conversation' | 'phone' | 'control centre' | null;
}

export interface Memory {
  id: number;
  /** Names exactly what is shown here. A change sends it back. */
  version: string;
  person_id: number | null;
  kind: 'fact' | 'preference' | 'summary';
  text: string;
  source: string;
  created_at: number;
}

export interface Reminder {
  id: number;
  person_id: number;
  text: string;
  due_at: number;
  due_text: string;
}

export interface VoiceClaim {
  id: number;
  claimed_name: string;
  person_id: number | null;
  created_at: number;
  /** From an earlier version of Pebbo: it links nobody and can only be rejected. */
  outdated: boolean;
  /** Whether the permission was said in this very request. */
  agreed: boolean;
  /** The people the core would link this voice to right now. */
  candidates: number[];
}

export interface Device {
  id: number;
  name: string;
  board: string;
  status: 'pending' | 'paired';
  online: boolean;
  last_seen_at: number | null;
  /** The name of the paired body whose place a waiting one would take. */
  replaces?: string | null;
  /** The names of further entries of that body, from an earlier version. They go. */
  drops?: string[];
}

const BASE = '/api/control';

/** The core refused a request. `detail` is its own message, usually in German (see i18n/core.ts). */
export class CoreError extends Error {
  constructor(
    readonly status: number,
    readonly detail?: string,
  ) {
    super(detail ?? `The core answered with status ${status}.`);
    this.name = 'CoreError';
  }
}

/** The core tried to send an approved handoff, but the other instance did not confirm it. */
export class NotDelivered extends Error {
  constructor(readonly peer: string) {
    super(`${peer} did not confirm the handoff.`);
    this.name = 'NotDelivered';
  }
}

/**
 * Which restored backup the core works with, as it was when this page got its first answer. The page
 * never takes over a later one: what it shows can then be about entries the core no longer has, so
 * the core refuses its changes until it is reloaded (see pebbo/restored.py).
 */
const RESTORED = 'X-Pebbo-Restored';
let restored: string | undefined;

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = {};
  if (init?.body) headers['Content-Type'] = 'application/json';
  if (restored) headers[RESTORED] = restored;
  const response = await fetch(`${BASE}${path}`, { ...init, headers });
  if (response.ok) restored ??= response.headers.get(RESTORED) ?? '';
  if (!response.ok) {
    const body = (await response.json().catch(() => undefined)) as { detail?: unknown } | undefined;
    throw typeof body?.detail === 'string' ? new CoreError(response.status, body.detail) : new CoreError(response.status);
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

export const send = (method: string, body?: unknown): RequestInit =>
  body === undefined ? { method } : { method, body: JSON.stringify(body) };

export const controlApi = {
  people: () => request<Person[]>('/people'),
  addPerson: (name: string, role: Role) => request<Person>('/people', send('POST', { name, role })),
  updatePerson: (id: number, patch: { name?: string; voice_enabled?: boolean; agreed_to?: string; voice_paused?: boolean }) =>
    request<Person>(`/people/${id}`, send('PATCH', patch)),
  removePerson: (id: number) => request<void>(`/people/${id}`, send('DELETE')),
  resetVoice: (id: number) => request<void>(`/people/${id}/voice`, send('DELETE')),
  voiceClaims: () => request<VoiceClaim[]>('/voice-claims'),
  confirmClaim: (id: number, personId: number) =>
    request<void>(`/voice-claims/${id}/confirm`, send('POST', { person_id: personId })),
  rejectClaim: (id: number) => request<void>(`/voice-claims/${id}`, send('DELETE')),
  memories: () => request<Memory[]>('/memories'),
  addMemory: (personId: number | null, text: string) =>
    request<Memory>('/memories', send('POST', { person_id: personId, text })),
  /** Counts only for the entry as it was shown. */
  updateMemory: ({ id, version }: Memory, text: string) => request<void>(`/memories/${id}`, send('PATCH', { text, version })),
  deleteMemory: (id: number) => request<void>(`/memories/${id}`, send('DELETE')),
  reminders: () => request<Reminder[]>('/reminders'),
  cancelReminder: (id: number) => request<void>(`/reminders/${id}`, send('DELETE')),
  devices: () => request<Device[]>('/devices'),
  pairDevice: (code: string) => request<Device>('/devices/pair', send('POST', { code })),
  renameDevice: (id: number, name: string) => request<Device>(`/devices/${id}`, send('PATCH', { name })),
  removeDevice: (id: number) => request<void>(`/devices/${id}`, send('DELETE')),
};
