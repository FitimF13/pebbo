/** Client for the compute device endpoints of the control centre API. */
import { request, send } from './api';

/** A computer Pebbo thinks on. Pebbo tries them in the order of the list. */
export interface ComputeDevice {
  id: number;
  name: string;
  /** Empty while `needs_address` is set: the core never gives out an address it no longer accepts. */
  base_url: string;
  /** An earlier version stored an address Pebbo no longer accepts. Pebbo does not use this computer until its address is entered again. */
  needs_address?: boolean;
  model: string;
  position: number;
  reachable: boolean | null;
  active: boolean;
  removable: boolean;
}

export const computeApi = {
  list: () => request<ComputeDevice[]>('/compute'),
  add: (name: string, baseUrl: string, model: string) =>
    request<ComputeDevice>('/compute', send('POST', { name, base_url: baseUrl, model })),
  move: (id: number, position: number) => request<void>(`/compute/${id}`, send('PATCH', { position })),
  setAddress: (id: number, baseUrl: string) => request<ComputeDevice>(`/compute/${id}/address`, send('PUT', { base_url: baseUrl })),
  remove: (id: number) => request<void>(`/compute/${id}`, send('DELETE')),
};

/** Completes an address to Ollama's API: its usual port if none is given, and the `/v1` path. */
export function ollamaUrl(address: string): string {
  const base = address.trim().replace(/\/$/, '');
  if (base.endsWith('/v1')) return base;
  const hasPort = /:\d+$/.test(base);
  return `${hasPort ? base : `${base}:11434`}/v1`;
}
