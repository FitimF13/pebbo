/** Client for the routine endpoints of the control centre API. */
import type { ApprovalTarget } from '@pebbo/contracts';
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
  /** The routine read back in the language of the core, as Pebbo says it. */
  description: string;
  status: RoutineStatus;
  waiting_for_owner: boolean;
  needs_owner: boolean;
  /** A paused one without a valid approval, so letting it run again approves it anew. */
  approval_missing?: boolean;
  needs_review?: boolean;
  review_unavailable?: boolean;
  /** The integrations it needs that are blocked, by name. */
  blocked?: string[];
  /** Only what is read here. Days count from Monday as 0, and none means every day. */
  trigger: { type: string; at?: string; weekdays?: number[]; offset_minutes?: number };
  conditions: { type: string; days?: number[] }[];
  actions: { type: string; text?: string; spoken_en?: string }[];
  cooldown_minutes: number;
  daily_limit: number;
  created_at: number;
  last_run_at: number | null;
}

/** What is left out stays as it is. */
export interface RoutineChange {
  name?: string;
  /** "07:30" */
  at?: string;
  weekdays?: number[];
  cooldown_minutes?: number;
  texts?: { step: number; text: string }[];
}

export interface RoutinePreview {
  preview: string | null;
  steps: {
    text: string;
    tool: string;
    targets: ApprovalTarget[];
    blocked?: boolean;
    unchecked_selectors?: string[];
    asks_each_time?: boolean;
  }[];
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

export const WEEK = [0, 1, 2, 3, 4, 5, 6];

/** The days a routine can start on, or nothing if a sunrise or sunset moves it to another one. */
export function daysOf({ trigger, conditions }: Routine): number[] | undefined {
  const selections = conditions.flatMap(({ type, days }) => (type === 'weekday' && days ? [days] : []));
  if (trigger.weekdays?.length) {
    if (selections.length > 0 && trigger.offset_minutes) return undefined;
    selections.push(trigger.weekdays);
  }
  return WEEK.filter((day) => selections.every((days) => days.includes(day)));
}

export const routinesApi = {
  routines: () => request<Routine[]>('/routines'),
  preview: ({ id, version }: Routine) =>
    request<RoutinePreview>(`/routines/${id}/preview`, send('POST', { version })),
  edit: ({ id, version }: Routine, change: RoutineChange) =>
    request<Routine>(`/routines/${id}`, send('PATCH', { version, ...change })),
  setStatus: ({ id, version }: Routine, status: 'active' | 'paused', preview?: string) =>
    request<Routine>(`/routines/${id}/status`, send('POST', { status, version, preview })),
  /** Lets a paused routine run again whose approval is missing. The core refuses that without `approve`. */
  approveAgain: ({ id, version }: Routine) =>
    request<Routine>(`/routines/${id}/status`, send('POST', { status: 'active', version, approve: true })),
  test: (id: number) => request<{ say: string; run: RoutineRun }>(`/routines/${id}/test`, send('POST')),
  remove: ({ id, version }: Routine) =>
    request<void>(`/routines/${id}?version=${encodeURIComponent(version)}`, send('DELETE')),
  runs: (routineId?: number) =>
    request<RoutineRun[]>(routineId === undefined ? '/routine-runs' : `/routine-runs?routine_id=${routineId}`),
};
