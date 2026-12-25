/** Client for the providers outside the home, see docs/providers.md. */
import { request, send } from './api';

export type Outcome = 'open' | 'answered' | 'error' | 'timeout' | 'empty' | 'refused' | 'stopped';

/** An attempt to ask, also one stopped before it was sent. The core never notes what was asked or answered. */
export interface ProviderRequest {
  person_id: number | null;
  host: string;
  at: number;
  seconds: number | null;
  outcome: Outcome;
  status: number | null;
}

export interface ProviderConsent {
  person_id: number;
  agreed_at: number;
  daily_limit: number;
  /** Hard questions may also go when the person does not ask for it in the sentence. */
  by_itself: boolean;
  used_today: number;
  /** The key cannot be read any more, so nothing is asked for this person. */
  locked: boolean;
}

export interface Provider {
  id: number;
  name: string;
  base_url: string;
  host: string;
  model: string;
  enabled: boolean;
  consents: ProviderConsent[];
  last_answer: ProviderRequest | null;
  last_error: ProviderRequest | null;
}

export type StaysHome =
  | 'everyday'
  | 'vague'
  | 'length'
  | 'contact'
  | 'command'
  | 'personal'
  | 'topic'
  | 'name'
  | 'stored'
  | 'devices'
  | 'more'
  | 'form';

export interface Preview {
  kind: 'local' | 'hard' | 'private';
  reason: 'general' | StaysHome;
  /** Whether it goes when the person asks for it in the sentence, and with the second switch without that. */
  on_request: boolean;
  by_itself: boolean;
  url: string;
  /** Exactly what the provider would get. */
  content: string;
  /** Stands for what was shown. A consent without it, or after a change, is refused. */
  seen: string;
}

export const providersApi = {
  list: () => request<Provider[]>('/providers'),
  requests: () => request<ProviderRequest[]>('/providers/requests'),
  add: (name: string, baseUrl: string, model: string) =>
    request<Provider>('/providers', send('POST', { name, base_url: baseUrl, model })),
  enable: (id: number, enabled: boolean) => request<Provider>(`/providers/${id}`, send('PATCH', { enabled })),
  remove: (id: number) => request<void>(`/providers/${id}`, send('DELETE')),
  preview: (id: number, question: string) => request<Preview>(`/providers/${id}/preview`, send('POST', { question })),
  agree: (id: number, personId: number, key: string, seen: string, dailyLimit: number, byItself: boolean) =>
    request<Provider>(
      `/providers/${id}/people/${personId}`,
      send('PUT', { key, seen, daily_limit: dailyLimit, by_itself: byItself }),
    ),
  letGoByItself: (id: number, personId: number, byItself: boolean) =>
    request<Provider>(`/providers/${id}/people/${personId}`, send('PATCH', { by_itself: byItself })),
  withdraw: (id: number, personId: number) => request<void>(`/providers/${id}/people/${personId}`, send('DELETE')),
};
