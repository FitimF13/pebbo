/** Response of the core's `GET /health` endpoint. */
export interface HealthResponse {
  status: 'ok';
  version: string;
}

export * from './approvals';
export * from './delivery';
export * from './voice';
export * from './face';
export * from './lists';
export * from './phone';
export * from './relay';
export * from './routines';
