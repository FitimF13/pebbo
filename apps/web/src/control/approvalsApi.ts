/** Client for the approvals of the control centre API. The types are shared with the phone app. */
import type { Approval, ApprovalDecision } from '@pebbo/contracts';
import { CoreError, DecisionUnclear, request, send } from './api';

/** Whether a request can still be decided by someone. The core checks the time again. */
export const isOpen = (approval: Approval, now: number): boolean => approval.status === 'pending' && now < approval.expires_at;

export const approvalsApi = {
  list: () => request<Approval[]>('/approvals'),
  /**
   * Sends one yes or no, exactly once. Throws `CoreError` if the core refused it, and
   * `DecisionUnclear` if nobody can tell whether it counted: no answer, an error while the core
   * worked on it, or an answer about something else.
   */
  decide: async (id: number, approve: boolean): Promise<Approval> => {
    const decision: ApprovalDecision = { approve };
    let result: Approval | undefined;
    try {
      result = await request<Approval | undefined>(`/approvals/${id}`, send('POST', decision));
    } catch (error) {
      if (error instanceof CoreError && error.status < 500) throw error;
      throw new DecisionUnclear();
    }
    if (result?.id !== id || typeof result.status !== 'string' || result.status === 'pending') throw new DecisionUnclear();
    return result;
  },
};
