/** Client for the approvals of the control centre API. The types are shared with the phone app. */
import type { AppApproval, ApprovalDecision } from '@pebbo/contracts';
import { CoreError, request, send } from './api';

/** A yes or no was sent, but no usable answer came back. It may or may not have counted. */
export class DecisionUnclear extends Error {
  constructor() {
    super('The core did not confirm the decision.');
    this.name = 'DecisionUnclear';
  }
}

/** Whether a request can still be decided by someone. The core checks the time again. */
export const isOpen = (approval: AppApproval, now: number): boolean => approval.status === 'pending' && now < approval.expires_at;

export const approvalsApi = {
  list: () => request<AppApproval[]>('/approvals'),
  /**
   * Sends one yes or no, exactly once. Throws `CoreError` if the core refused it, and
   * `DecisionUnclear` if nobody can tell whether it counted: no answer, an error while the core
   * worked on it, or an answer about something else.
   */
  decide: async (id: number, approve: boolean): Promise<AppApproval> => {
    const decision: ApprovalDecision = { approve };
    let result: AppApproval | undefined;
    try {
      result = await request<AppApproval | undefined>(`/approvals/${id}`, send('POST', decision));
    } catch (error) {
      if (error instanceof CoreError && error.status < 500) throw error;
      throw new DecisionUnclear();
    }
    if (result?.id !== id || typeof result.status !== 'string' || result.status === 'pending') throw new DecisionUnclear();
    return result;
  },
};
