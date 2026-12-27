/** Response of the core's `GET /health` endpoint. */
export interface HealthResponse {
  status: 'ok';
  version: string;
  /** What the core listens and speaks in. An older core does not say it. */
  language?: 'de' | 'en';
}

export * from './approvals';
export * from './delivery';
export * from './voice';
export * from './face';
export * from './lists';
export * from './phone';
export * from './relay';
export * from './routines';
