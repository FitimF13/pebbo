/** Client for the routine endpoints of the control centre API. */
import { request, send } from './api';

export type RoutineStatus = 'draft' | 'active' | 'paused';

export interface Routine {
  id: number;
  /**
   * Names the routine as it is shown here. Every decision sends it back, and the core refuses one
   * that was made for another version (409). A number alone can belong to another routine by now.
   */
  version: string;
  person_id: number;
  name: string;
  text: string;
  /** The routine read back in German, as Pebbo says it. */
  description: string;
  status: RoutineStatus;
  waiting_for_owner: boolean;
  needs_owner: boolean;
  cooldown_minutes: number;
  daily_limit: number;
  created_at: number;
  last_run_at: number | null;
}

export interface RoutineStep {
  text: string;
  ok: boolean;
  outcome?: string;
}

export interface RoutineRun {
  id: number;
  routine_id: number;
  started_at: number;
  trigger: string;
  conditions: RoutineStep[];
  actions: RoutineStep[];
  result: 'done' | 'partial' | 'failed' | 'skipped' | 'cooldown' | 'limit' | 'test';
  dry_run: boolean;
}

export const routinesApi = {
  routines: () => request<Routine[]>('/routines'),
  setStatus: ({ id, version }: Routine, status: 'active' | 'paused') =>
    request<Routine>(`/routines/${id}/status`, send('POST', { status, version })),
  test: (id: number) => request<{ say: string; run: RoutineRun }>(`/routines/${id}/test`, send('POST')),
  remove: ({ id, version }: Routine) =>
    request<void>(`/routines/${id}?version=${encodeURIComponent(version)}`, send('DELETE')),
  runs: (routineId?: number) =>
    request<RoutineRun[]>(routineId === undefined ? '/routine-runs' : `/routine-runs?routine_id=${routineId}`),
};
