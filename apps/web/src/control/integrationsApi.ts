/** Client for the integration endpoints of the control centre API. */
import { request, send } from './api';

/** Who may use an integration's tools. Guests never see device states, whatever is chosen here. */
export type IntegrationPermission = 'everyone' | 'household' | 'owner';

export interface IntegrationStatus {
  state: 'connected' | 'error' | 'disabled';
  message: string;
  tools: string[];
  live_context: boolean;
  checked_at: number | null;
}

/** An MCP server, for example Home Assistant. The core never sends the access token back. */
export interface Integration {
  id: number;
  name: string;
  url: string;
  permission: IntegrationPermission;
  enabled: boolean;
  allow_public: boolean;
  /** The owner named this server as the home's Home Assistant, so its devices are judged one by one. */
  home_assistant: boolean;
  has_token: boolean;
  public_host: string | null;
  /** The host a public address is allowed for as stored, also while nothing is let through. */
  allowed_host: string | null;
  status: IntegrationStatus;
}

export interface IntegrationInput {
  name: string;
  url: string;
  token: string;
  permission: IntegrationPermission;
  allow_public: boolean;
  home_assistant: boolean;
}

/** What the owner changes, and the address they saw then: the core refuses it for another server. */
export type IntegrationPatch = Partial<IntegrationInput> & { enabled?: boolean; shown: string };

export const integrationsApi = {
  list: () => request<Integration[]>('/integrations'),
  add: (input: IntegrationInput) => request<Integration>('/integrations', send('POST', input)),
  update: (id: number, patch: IntegrationPatch) => request<Integration>(`/integrations/${id}`, send('PATCH', patch)),
  refresh: (id: number) => request<Integration>(`/integrations/${id}/refresh`, send('POST')),
  remove: (id: number, shown: string) => request<void>(`/integrations/${id}`, send('DELETE', { shown })),
};
