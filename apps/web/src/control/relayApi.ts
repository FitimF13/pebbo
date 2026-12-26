/** Client for the relay that lets phones reach Pebbo away from home, see docs/relay.md. */
import { request, send } from './api';

export type RelayState = 'off' | 'connecting' | 'connected' | 'unreachable' | 'refused' | 'replaced' | 'outdated' | 'locked';

export interface RelayStatus {
  enabled: boolean;
  /** Empty if there is none. */
  address: string;
  state: RelayState;
  /** The line for the operator of the relay. Nobody can sign in with it. */
  admission: string;
  /** The identity by which phones recognise this Pebbo. */
  identity: 'ready' | 'missing' | 'damaged' | 'unusable';
}

export const relayApi = {
  read: () => request<RelayStatus>('/relay'),
  /** `shown` is the address the owner sees, empty for none. If another one is stored by now, nothing changes. */
  save: (shown: string, address: string, enabled: boolean) =>
    request<RelayStatus>('/relay', send('PUT', { shown, address, enabled })),
  createIdentity: () => request<RelayStatus>('/relay/identity', send('POST')),
};
