/**
 * Routines on the phone (`/api/app/routines`), see core/src/pebbo/routines/app_api.py and
 * docs/routines.md. The core decides who sees and manages them. core/tests/test_app_contracts.py
 * holds these types against its real answers.
 */

/**
 * How a start ended. `skipped`: a condition was not met. `cooldown` and `limit`: it ran too recently,
 * or too often that day. Later versions of the core can send others.
 */
export type RoutineResult = 'done' | 'partial' | 'failed' | 'skipped' | 'cooldown' | 'limit' | 'test';

export interface RoutinePerson {
  id: number;
  name: string;
}

export interface RoutineLastRun {
  started_at: number;
  result: RoutineResult;
}

/** `GET /api/app/routines` */
export interface AppRoutine {
  id: number;
  /** Names exactly what is shown here. A decision sends it back, and any other version gets 409. */
  version: string;
  name: string;
  /** The routine in the core's own words. */
  description: string;
  /** Who taught it. The owner also sees the routines of others. */
  person: RoutinePerson;
  /** `waiting`: the owner has not approved it yet. */
  status: 'active' | 'paused' | 'waiting';
  /** A step needs an integration that is blocked, so it does nothing. Earlier versions of the core do not say so. */
  blocked?: boolean;
  /** Whether this person can let it run, or what that takes: the owner's approval in the control centre, or the owner. */
  resume: 'allowed' | 'approval' | 'owner';
  last_run: RoutineLastRun | null;
}

/** `POST /api/app/routines/{id}/status` answers with the routine as it is then. */
export interface RoutineStatusChange {
  status: 'active' | 'paused';
  version: string;
}
