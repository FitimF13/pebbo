/** Client for the endpoints about a second Pebbo: pairing and handoffs with approval. */
import { request, send } from './api';

export interface Peer {
  id: number;
  name: string;
  address: string;
  created_at: number;
}

export interface Handoff {
  id: number;
  peer: string;
  direction: 'out' | 'in';
  person: string;
  content: string;
  status: 'pending' | 'sent' | 'rejected' | 'failed' | 'received';
  created_at: number;
}

export interface InstancesOverview {
  name: string;
  address: string;
  peers: Peer[];
  handoffs: Handoff[];
}

export const instancesApi = {
  overview: () => request<InstancesOverview>('/instances'),
  invite: () => request<{ code: string }>('/instances/invite', send('POST')),
  connect: (address: string, code: string) => request<Peer>('/instances/connect', send('POST', { address, code })),
  decide: (id: number, approve: boolean) => request<Handoff>(`/instances/handoffs/${id}`, send('POST', { approve })),
  remove: (id: number) => request<void>(`/instances/${id}`, send('DELETE')),
};
