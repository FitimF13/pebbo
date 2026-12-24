import { APPROVAL_STATUSES, type Approval, type ApprovalStatus } from '@pebbo/contracts';

/** What to show for a request. `unknown`: it ran, but nobody knows with what result. */
export type ShownState = ApprovalStatus | 'unknown' | 'other';

export function stateOf({ status, outcome }: Approval): ShownState {
  if (!APPROVAL_STATUSES.includes(status)) return 'other';
  return status === 'failed' && outcome === 'interrupted' ? 'unknown' : status;
}

/** Shows characters that are invisible or turn the direction of a text around, so nothing hides behind them. */
export const visible = (text: string): string =>
  text.replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, (character) => `\\u{${character.codePointAt(0)!.toString(16)}}`);

/** A value exactly as the core sent it, with the quotes that tell the text "1" from the number 1. */
export const exact = (value: unknown): string => visible(JSON.stringify(value) ?? '');
