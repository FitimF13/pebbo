/**
 * Requests that wait for a one-time approval (core/src/pebbo/approvals/api.py), shared by the
 * control centre (`/api/control/approvals`) and the phone app (`/api/app/approvals`).
 *
 * The core decides who may see, approve and turn down what. A client shows what it gets and sends
 * the number of a request with a yes or a no, never a tool or arguments.
 */

/**
 * pending: waits for a decision. executing: approved and running, which uses the approval up.
 * done and failed: it ran, see `outcome`. denied: turned down. revoked: the person who asked took
 * it back. expired: nobody decided in time. invalid: something it was bound to changed.
 */
export const APPROVAL_STATUSES = ['pending', 'executing', 'done', 'failed', 'denied', 'revoked', 'expired', 'invalid'] as const;
export type ApprovalStatus = (typeof APPROVAL_STATUSES)[number];

export interface ApprovalPerson {
  id: number;
  /** Empty if the person was removed in the meantime. */
  name: string;
}

/** A device the call reaches, as the device list of the integration names it. */
export interface ApprovalTarget {
  /** All names of the device, separated by commas. */
  name: string;
  domain: string;
  area: string;
  /** The device class, for example `garage`. Often empty. */
  kind: string;
}

/** An entry of `GET /approvals`, and the answer to a decision. */
export interface Approval {
  /** Random and never given out twice. It says nothing about the order. */
  id: number;
  tool: string;
  /** `pebbo` for Pebbo's own tools, otherwise `mcp:` and the name of the integration. */
  source: string;
  /**
   * The exact arguments the call runs with. Empty once the request is closed. `null` when they are
   * not for this reader, which is not the same as a call without arguments: say so.
   */
  arguments: Record<string, unknown> | null;
  /** Empty when the core cannot tell which devices the call reaches. */
  targets: ApprovalTarget[];
  policy: 'confirm' | 'owner';
  /** Why it needs an approval, as a code of core/src/pebbo/approvals/policy.py. */
  reason: string;
  /** `voice`, `phone:<id>`, `routine:<id>` or empty. */
  origin: string;
  /** Whose permissions the call uses. */
  actor: ApprovalPerson;
  requester: ApprovalPerson;
  approver: ApprovalPerson;
  status: ApprovalStatus;
  /** A code. `failed` with `interrupted`: nobody knows whether the call took effect. */
  outcome: string;
  created_at: number;
  expires_at: number;
  decided_at: number | null;
  /** What the reader may do at the moment of the answer. The core checks it again. */
  can_approve: boolean;
  can_deny: boolean;
}

/** `POST /approvals/{id}`. No to one's own request withdraws it. */
export interface ApprovalDecision {
  approve: boolean;
}
