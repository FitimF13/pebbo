import type { Approval } from '@pebbo/contracts';
import { useCallback, useMemo, useRef, useState } from 'react';
import { useI18n } from '../i18n';
import { stateOf } from './approvalState';
import { DecisionUnclear } from './api';
import { approvalsApi } from './approvalsApi';
import { useResource, type Resource } from './useResource';

const REFRESH_MS = 4000;

export interface ApprovalsState {
  resource: Resource<Approval[]>;
  /** The requests as the core has them now. Missing while that is not known. */
  current: Approval[] | undefined;
  /** Decisions that are on their way. */
  sending: ReadonlySet<number>;
  /** Requests whose last decision got no clear answer. */
  unclear: ReadonlySet<number>;
  /** Decided on this page, so the result was already said. */
  decidedHere: ReadonlySet<number>;
  decide(id: number, approve: boolean): void;
}

const having = (set: ReadonlySet<number>, id: number, wanted: boolean): ReadonlySet<number> => {
  const next = new Set(set);
  if (wanted) next.add(id);
  else next.delete(id);
  return next;
};

/**
 * The requests for an approval and the decisions made here. Lives above the sections, so a decision
 * is not forgotten when someone looks elsewhere. Kept in memory only, and nothing of it is logged.
 */
export function useApprovals(): ApprovalsState {
  const { t } = useI18n();
  const resource = useResource(approvalsApi.list, REFRESH_MS);
  const { data, loadError, run } = resource;
  const [answers, setAnswers] = useState<ReadonlyMap<number, Approval>>(new Map());
  const [sending, setSending] = useState<ReadonlySet<number>>(new Set());
  const [unclear, setUnclear] = useState<ReadonlySet<number>>(new Set());
  /** Two clicks can come before the page has changed. */
  const running = useRef(new Set<number>());

  // A list read before the decision can arrive after it. A decided request never opens again.
  const known = useMemo(
    () => data?.map((request) => (request.status === 'pending' || request.status === 'executing' ? (answers.get(request.id) ?? request) : request)),
    [answers, data],
  );

  const decide = useCallback(
    (id: number, approve: boolean) => {
      if (running.current.has(id)) return;
      running.current.add(id);
      setSending((now) => having(now, id, true));
      setUnclear((now) => having(now, id, false));
      const send = async () => {
        try {
          const answer = await approvalsApi.decide(id, approve);
          setAnswers((now) => new Map(now).set(id, answer));
          return answer;
        } catch (error) {
          if (error instanceof DecisionUnclear) setUnclear((now) => having(now, id, true));
          throw error;
        }
      };
      // It also reads the list again, so nothing can be decided before the state is known.
      void run(send, (answer) => t.approvals.results[stateOf(answer)]).finally(() => {
        running.current.delete(id);
        setSending((now) => having(now, id, false));
      });
    },
    [run, t],
  );

  const decidedHere = useMemo(() => new Set(answers.keys()), [answers]);
  return {
    resource: { ...resource, data: known },
    current: loadError === undefined ? known : undefined,
    sending,
    unclear,
    decidedHere,
    decide,
  };
}
