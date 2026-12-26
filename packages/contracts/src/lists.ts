/**
 * A person's lists, tasks and plans on the phone (`/api/app/lists`), see core/src/pebbo/lists_api.py.
 * Everyone sees only their own. core/tests/test_app_contracts.py holds these types against the core's
 * real answers.
 */

export type ListEntryKind = 'list' | 'task' | 'plan';

/** `GET /api/app/lists` */
export interface AppListEntry {
  id: number;
  /** Names exactly what is shown here. A change sends it back, and any other version gets 409. */
  version: string;
  kind: ListEntryKind;
  /** The list or plan it stands on, or empty. */
  list: string;
  text: string;
  /** The day it is due, as 2027-01-15. */
  due: string | null;
  done: boolean;
  /** `voice` or `app`: where it was asked for. */
  source: string;
  created_at: number;
}

/**
 * `PUT /api/app/lists/{id}` answers with the entry as it is then. What is left out stays, and `null`
 * takes the day away. `DELETE` wants the version alone.
 */
export interface ListEntryChange {
  version: string;
  text?: string;
  due?: string | null;
  done?: boolean;
}
