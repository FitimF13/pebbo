/** Client for the compute device endpoints of the control centre API. */
import { request, send } from './api';

/** A computer Pebbo thinks on. Pebbo tries them in the order of the list. */
export interface ComputeDevice {
  id: number;
  name: string;
  base_url: string;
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
  moveUp: (id: number) => request<void>(`/compute/${id}`, send('PATCH', { position: -1 })),
  remove: (id: number) => request<void>(`/compute/${id}`, send('DELETE')),
};

/** Completes an address to Ollama's API: its usual port if none is given, and the `/v1` path. */
export function ollamaUrl(address: string): string {
  const base = address.trim().replace(/\/$/, '');
  if (base.endsWith('/v1')) return base;
  const hasPort = /:\d+$/.test(base);
  return `${hasPort ? base : `${base}:11434`}/v1`;
}
