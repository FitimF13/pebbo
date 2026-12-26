import type { AppApproval, ApprovalStatus } from '@pebbo/contracts';
import type { Messages } from '../i18n';

/** A failed call can still have taken effect. Only the core can tell us more. */
export type ShownState = ApprovalStatus | 'notSent' | 'unknown' | 'other';

const KNOWN: Record<ApprovalStatus, true> = {
  pending: true,
  executing: true,
  done: true,
  failed: true,
  denied: true,
  revoked: true,
  expired: true,
  invalid: true,
};

export function stateOf({ status, dispatch }: AppApproval): ShownState {
  if (!Object.hasOwn(KNOWN, status)) return 'other';
  if (status !== 'failed') return status;
  if (dispatch === 'not_sent') return 'notSent';
  return dispatch === 'rejected' ? 'failed' : 'unknown';
}

/** The text for a code of the core, if there is one. A later core can send others. */
export const textFor = (texts: Record<string, string>, code: string): string | undefined => (Object.hasOwn(texts, code) ? texts[code] : undefined);

/** What became of a request, with the reason if it became invalid. */
export function resultOf(approval: AppApproval, t: Messages): string {
  if (approval.status === 'failed' && approval.outcome === 'restart') return t.approvals.invalid.restart;
  const state = stateOf(approval);
  return (state === 'invalid' && textFor(t.approvals.invalid, approval.outcome)) || t.approvals.results[state];
}

/** Shows characters that are invisible or turn the direction of a text around, so nothing hides behind them. */
export const visible = (text: string): string =>
  text.replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, (character) => `\\u{${character.codePointAt(0)!.toString(16)}}`);

/** A value exactly as the core sent it, with the quotes that tell the text "1" from the number 1. */
export const exact = (value: unknown): string =>
  visible(JSON.stringify(value, (_, part: unknown) => (part === Infinity || part === -Infinity ? '∞' : part)) ?? '');

/** Whether a number in it is so large that reading the answer of the core may have rounded it. */
export function isRounded(value: unknown): boolean {
  if (typeof value === 'number') return !Number.isFinite(value) || (Number.isInteger(value) && !Number.isSafeInteger(value));
  return typeof value === 'object' && value !== null && Object.values(value).some(isRounded);
}
