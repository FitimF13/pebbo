/** Client for the control centre API of the Pebbo core. */

export type Role = 'owner' | 'adult' | 'child' | 'colleague';

export interface Person {
  id: number;
  name: string;
  role: Role;
  voice_enabled: boolean;
  voice_samples: number;
}

export interface Memory {
  id: number;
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
}

export interface Device {
  id: number;
  name: string;
  board: string;
  status: 'pending' | 'paired';
  online: boolean;
  last_seen_at: number | null;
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

/** A yes or no was sent, but no usable answer came back. It may or may not have counted. */
export class DecisionUnclear extends Error {
  constructor() {
    super('The core did not confirm the decision.');
    this.name = 'DecisionUnclear';
  }
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const options: RequestInit = { ...init };
  if (init?.body) options.headers = { 'Content-Type': 'application/json' };
  const response = await fetch(`${BASE}${path}`, options);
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
  updatePerson: (id: number, patch: { name?: string; voice_enabled?: boolean }) =>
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
  updateMemory: (id: number, text: string) => request<void>(`/memories/${id}`, send('PATCH', { text })),
  deleteMemory: (id: number) => request<void>(`/memories/${id}`, send('DELETE')),
  reminders: () => request<Reminder[]>('/reminders'),
  cancelReminder: (id: number) => request<void>(`/reminders/${id}`, send('DELETE')),
  devices: () => request<Device[]>('/devices'),
  pairDevice: (code: string) => request<Device>('/devices/pair', send('POST', { code })),
  renameDevice: (id: number, name: string) => request<Device>(`/devices/${id}`, send('PATCH', { name })),
  removeDevice: (id: number) => request<void>(`/devices/${id}`, send('DELETE')),
};
