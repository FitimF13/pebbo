import type { AppApproval } from '@pebbo/contracts';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useI18n } from '../i18n';
import { resultOf, stateOf, type ShownState } from './approvalState';
import { CoreError } from './api';
import { approvalsApi, DecisionUnclear } from './approvalsApi';
import { useShell } from './shell';
import { useResource, type Resource } from './useResource';

const REFRESH_MS = 4000;

/** What went wrong with the last decision about one request. */
export interface Problem {
  /**
   * unclear: no usable answer. vanished: the request is gone after a yes that may have counted.
   * gone: it is gone, and no yes was sent from here. refused: the core did not take the decision.
   */
  kind: 'unclear' | 'vanished' | 'gone' | 'refused';
  error: unknown;
  /** The message was closed, or the core has said since what holds. */
  hidden: boolean;
  /** Someone asked to decide anew. Without that, no further decision is sent. */
  renewed: boolean;
  /** The state that was already read out. */
  said?: ShownState;
  /** Where the decision was made. */
  place: Element | undefined;
}

export interface ApprovalsState {
  resource: Resource<AppApproval[]>;
  /** The requests as the core has them now. Missing while that is not known. */
  current: AppApproval[] | undefined;
  /** Decisions that are on their way. */
  sending: ReadonlySet<number>;
  /** By request, so what happens to one never hides what happened to another. */
  problems: ReadonlyMap<number, Problem>;
  /** What the core answered to decisions made here. */
  answers: ReadonlyMap<number, AppApproval>;
  /** What became of it was already said in a notice. */
  announced: ReadonlySet<number>;
  /** Tells a request apart from the others without its content. */
  nameOf(id: number): string;
  decide(id: number, approve: boolean): void;
  /** Allows another decision after a problem. */
  renew(id: number): void;
  dismiss(id: number): void;
}

function without<T>(map: ReadonlyMap<number, T>, id: number): ReadonlyMap<number, T> {
  const next = new Map(map);
  next.delete(id);
  return next;
}

const withPart = (map: ReadonlyMap<number, Problem>, id: number, part: Partial<Problem>): ReadonlyMap<number, Problem> => {
  const problem = map.get(id);
  return problem ? new Map(map).set(id, { ...problem, ...part }) : map;
};

/**
 * The requests for an approval and the decisions made here. Lives above the sections, so a decision
 * is not forgotten when someone looks elsewhere. Kept in memory only, and nothing of it is logged.
 */
export function useApprovals(): ApprovalsState {
  const { t, format } = useI18n();
  const { announce, holdFocus } = useShell();
  const [answers, setAnswers] = useState<ApprovalsState['answers']>(new Map());
  const [sending, setSending] = useState<ApprovalsState['sending']>(new Set());
  const [problems, setProblems] = useState<ApprovalsState['problems']>(new Map());
  const [announced, setAnnounced] = useState<ApprovalsState['announced']>(new Set());
  /** Clicks can come before the page has changed: what is on its way, and what waits for `renew`. */
  const running = useRef(new Set<number>());
  const blocked = useRef(new Set<number>());
  /** Requests with a yes that the core has not clearly refused. */
  const maybeRan = useRef(new Set<number>());
  const names = useRef(new Map<number, { number: number; time: number }>());

  const read = useCallback(async () => {
    const requests = await approvalsApi.list();
    const oldestFirst = [...requests].sort((a, b) => a.created_at - b.created_at);
    for (const { id, created_at: time } of oldestFirst) {
      if (!names.current.has(id)) names.current.set(id, { number: names.current.size + 1, time });
    }
    return requests;
  }, []);
  const resource = useResource(read, REFRESH_MS);
  const { data, loadError, reload } = resource;

  const nameOf = useCallback(
    (id: number) => {
      const { number, time } = names.current.get(id) ?? { number: 0, time: 0 };
      return t.approvals.name(number, format.time(time));
    },
    [format, t],
  );

  // A list read before the decision can arrive after it. A decided request never opens again.
  const known = useMemo(
    () => data?.map((request) => (request.status === 'pending' || request.status === 'executing' ? (answers.get(request.id) ?? request) : request)),
    [answers, data],
  );
  const current = loadError === undefined ? known : undefined;

  const decide = useCallback(
    (id: number, approve: boolean) => {
      if (running.current.has(id) || blocked.current.has(id)) return;
      running.current.add(id);
      const sentBefore = maybeRan.current.has(id);
      if (approve) maybeRan.current.add(id);
      const place = document.activeElement?.closest('.request') ?? undefined;
      setSending((now) => new Set(now).add(id));
      setProblems((now) => without(now, id));

      const send = async () => {
        try {
          const answer = await approvalsApi.decide(id, approve);
          // The answer can close the row someone has gone to since, before the list is read again.
          const settleFocus = holdFocus({ onlyIfGone: true });
          setAnswers((now) => new Map(now).set(id, answer));
          setAnnounced((now) => new Set(now).add(id));
          settleFocus();
          announce(`${nameOf(id)}: ${resultOf(answer, t)}`, id);
        } catch (error) {
          blocked.current.add(id);
          let kind: Problem['kind'] = error instanceof DecisionUnclear ? 'unclear' : 'refused';
          if (kind === 'refused') {
            // The core also answers 404 when a person in the request was removed while the call ran.
            if (error instanceof CoreError && error.status === 404) kind = maybeRan.current.has(id) ? 'vanished' : 'gone';
            else if (approve && !sentBefore) maybeRan.current.delete(id);
          }
          setProblems((now) => new Map(now).set(id, { kind, error, hidden: false, renewed: false, place }));
        }
        // Nothing can be decided again before the state is known.
        await reload();
        running.current.delete(id);
        setSending((now) => new Set([...now].filter((other) => other !== id)));
      };
      void send();
    },
    [announce, holdFocus, nameOf, reload, t],
  );

  // After a problem, the core still knows what became of the request, perhaps only much later.
  useEffect(() => {
    if (!current) return;
    let next = problems;
    for (const [id, problem] of problems) {
      if (sending.has(id)) continue;
      const request = current.find((candidate) => candidate.id === id);
      if (!request) {
        if (problem.kind === 'unclear') next = withPart(next, id, { kind: maybeRan.current.has(id) ? 'vanished' : 'gone', hidden: false });
        continue;
      }
      const state = stateOf(request);
      if (state === 'pending' || state === problem.said) continue;
      announce(`${nameOf(id)}: ${resultOf(request, t)}`, id);
      // A call that still runs has another result to come. That the core refused stays true.
      const settled = problem.kind === 'unclear' && state !== 'executing';
      next = settled ? without(next, id) : withPart(next, id, { said: state, hidden: problem.hidden || problem.kind === 'unclear' });
      setAnnounced((now) => new Set(now).add(id));
    }
    if (next === problems) return;
    // Someone may be on a button or a link of a message that goes now. Nobody else is moved.
    const about = document.activeElement?.closest<HTMLElement>('[data-about]')?.dataset.about;
    const place = about === undefined ? undefined : problems.get(Number(about))?.place;
    const settleFocus = holdFocus({ from: place?.isConnected ? place : undefined });
    setProblems(next);
    settleFocus();
  }, [announce, current, holdFocus, nameOf, problems, sending, t]);

  const renew = useCallback((id: number) => {
    blocked.current.delete(id);
    setProblems((now) => withPart(now, id, { renewed: true }));
  }, []);

  const dismiss = useCallback(
    (id: number) => {
      const place = problems.get(id)?.place;
      // The button to close the message goes with it.
      const settleFocus = holdFocus({ from: place?.isConnected ? place : undefined });
      setProblems((now) => withPart(now, id, { hidden: true }));
      settleFocus();
    },
    [holdFocus, problems],
  );

  return {
    resource: { ...resource, data: known, busy: sending.size > 0 },
    current,
    sending,
    problems,
    answers,
    announced,
    nameOf,
    decide,
    renew,
    dismiss,
  };
}
