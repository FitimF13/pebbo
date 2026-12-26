/**
 * Approvals on the phone (`/api/app/approvals`) and in the control centre (`/api/control/approvals`),
 * see core/src/pebbo/approvals and docs/approvals.md: the calls that wait for a person, and what
 * became of those closed in the last 24 hours. The core decides who sees, approves and ends a request. core/tests/test_app_contracts.py holds these types
 * against its real answers.
 */

/** `pending` waits, `executing` was approved and runs. Every other status is an end. */
export type ApprovalStatus = 'pending' | 'executing' | 'done' | 'failed' | 'denied' | 'revoked' | 'expired' | 'invalid';

export interface ApprovalPerson {
  id: number;
  /** Empty if the person was removed in the meantime. */
  name: string;
}

/** A device the call reaches, as Home Assistant lists it. */
export interface ApprovalTarget {
  name: string;
  domain: string;
  area: string;
  /** The device class, such as `garage`. Often empty. */
  kind: string;
}

/**
 * What both routes send. The phone's `GET /api/app/approvals` lists the waiting requests first and the newest first in each part. Keep
 * that order: `id` is drawn at random, says nothing about age and holds only for this installation.
 */
export interface AppApproval {
  id: number;
  tool: string;
  source: string;
  /** What the call runs with. `{}` once the request is closed, `null` if it is not this person's to read. */
  arguments: Record<string, unknown> | null;
  /** Filled only for a device action the core could judge by its devices. */
  targets: ApprovalTarget[];
  policy: 'confirm' | 'owner';
  /** Why it waits, as a code. Later versions of the core can send others. */
  reason: string;
  /** `voice`, `phone:<id>`, `routine:<id>` or empty. */
  origin: string;
  /** Whose permissions the call uses. */
  actor: ApprovalPerson;
  requester: ApprovalPerson;
  approver: ApprovalPerson;
  status: ApprovalStatus;
  /** Null while open. For a failed call, a missing or unrecognised value leaves the effect unknown. */
  dispatch?: 'not_sent' | 'rejected' | 'completed' | 'unknown' | null;
  /** How it ended, as a code. Later versions of the core can send others, and it can be empty. */
  outcome: string;
  created_at: number;
  expires_at: number;
  decided_at: number | null;
  /** What this phone's person, or the owner in the control centre, may do right now. The core checks it again with the decision. */
  can_approve: boolean;
  /** Turn it down, or withdraw it if they asked for it themselves. */
  can_deny: boolean;
}

/**
 * `POST` to one request (`/api/app/approvals/{id}`) answers with the request as it is afterwards. 404: not there, or not
 * this person's to see. 403: not theirs to approve. 409: no longer waiting.
 */
export interface ApprovalDecision {
  approve: boolean;
}
