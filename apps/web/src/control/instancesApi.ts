/** Client for the endpoints about a second Pebbo: pairing and handoffs with approval. */
import { NotDelivered, request, send } from './api';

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

/** An invitation ends after ten minutes in the core, which does not send the time along. */
export const INVITE_MS = 10 * 60 * 1000;

export const instancesApi = {
  overview: () => request<InstancesOverview>('/instances'),
  invite: () => request<{ code: string }>('/instances/invite', send('POST')),
  connect: (address: string, code: string) => request<Peer>('/instances/connect', send('POST', { address, code })),
  /** Approves and sends a handoff. Fails if the other instance did not confirm it. */
  approve: async (id: number) => {
    const handoff = await request<Handoff>(`/instances/handoffs/${id}`, send('POST', { approve: true }));
    if (handoff.status !== 'sent') throw new NotDelivered(handoff.peer);
    return handoff;
  },
  reject: (id: number) => request<Handoff>(`/instances/handoffs/${id}`, send('POST', { approve: false })),
  remove: (id: number) => request<void>(`/instances/${id}`, send('DELETE')),
};
