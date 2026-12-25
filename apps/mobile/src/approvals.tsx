/**
 * What waits for a yes, while the app is open. The core decides who may see, approve and end a
 * request, and what runs is what it stored. The app shows the list in the core's order, sends each
 * decision once, for exactly the request someone was asked about, and never tries again by itself
 * (docs/approvals.md, decision 164).
 */
import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react';
import { Alert } from 'react-native';
import * as Haptics from 'expo-haptics';
import type { AppApproval } from '@pebbo/contracts';
import { ApiError } from './api/client';
import { actionOf, inShort, isObscure, reasonOf, stateOf } from './approvalText';
import type { ErrorCode } from './errors';
import { useLatestStrings } from './i18n';
import type { Strings } from './i18n/de';
import { useNewestAnswer, usePolling } from './polling';
import { useSession } from './session';
import { useSingleRun } from './singleRun';

/** What became of the last decision made on this phone. */
export interface Outcome {
  approval: AppApproval;
  /** Why the core did not say what became of it. Without it, `approval` is the request as the core answered. */
  refused?: keyof Strings['approvals']['refused'];
}

interface Approvals {
  /** `undefined` until the first answer. */
  list: AppApproval[] | undefined;
  /** How many this person can approve now. */
  waiting: number;
  /** Why the list could not be read, if the last question failed. */
  error: ErrorCode | undefined;
  /** Ask for the list and say an error. */
  refresh(): Promise<void>;
  loading: boolean;
  /** Ask whether to approve or end a request, and send the answer once. */
  decide(approval: AppApproval, approve: boolean): void;
  /** The request whose decision is on its way. */
  deciding: number | undefined;
  /** Requests with a decision nobody knows the end of. They take no other one until a list shows that they still wait. */
  locked: ReadonlySet<number>;
  outcome: Outcome | undefined;
  dismiss(): void;
}

const ApprovalsContext = createContext<Approvals | undefined>(undefined);

export function useApprovals(): Approvals {
  const value = useContext(ApprovalsContext);
  if (!value) throw new Error('useApprovals needs an ApprovalsProvider.');
  return value;
}

export const isOpen = ({ status }: AppApproval) => status === 'pending' || status === 'executing';

/** Whether it ended as someone decided. */
export const isDone = ({ status }: AppApproval) => status === 'done' || status === 'denied' || status === 'revoked';

/** Whether ending the request takes back what this person asked for, instead of turning it down. */
export const isOwn = ({ requester, approver }: AppApproval, personId: number) =>
  requester.id === personId && approver.id !== personId;

export const outcomeText = ({ approval, refused }: Outcome, texts: Strings['approvals']) =>
  refused ? texts.refused[refused] : stateOf(approval, texts);

/** After these a list can still tell what became of the request. */
const OPEN_ENDED = new Set<Outcome['refused']>(['unknown', 'missing', 'earlier', 'waiting']);

/** Only an answer of the core says that a decision did not count. Everything else leaves it open. */
function refusalOf(error: unknown): NonNullable<Outcome['refused']> {
  const status = error instanceof ApiError ? error.status : 0;
  if (status === 403) return 'forbidden';
  if (status === 404) return 'missing';
  if (status === 409) return 'closed';
  return status >= 400 && status < 500 ? 'rejected' : 'unknown';
}

export function ApprovalsProvider({ children }: { children: ReactNode }) {
  const { person, client, active, handle, announce } = useSession();
  const strings = useLatestStrings();
  const { question, outdate } = useNewestAnswer(active);
  const [list, setList] = useState<AppApproval[]>();
  const [error, setError] = useState<ErrorCode>();
  const [outcome, setOutcome] = useState<Outcome>();
  const [deciding, setDeciding] = useState<number>();
  const [locked, setLocked] = useState<ReadonlySet<number>>(new Set());
  const known = useRef<AppApproval[] | undefined>(undefined);
  /** What the screen says about a decision nobody knows the end of, until a list tells the end. */
  const awaiting = useRef<Outcome | undefined>(undefined);
  /** Every request that ever had such a decision. However it ends, that decision may have done it. */
  const doubted = useRef(new Set<number>());
  const sent = useRef(0);

  const conclude = useCallback(
    (next: Outcome) => {
      const texts = strings.current.approvals;
      const more = next.refused ? OPEN_ENDED.has(next.refused) : isOpen(next.approval);
      awaiting.current = more ? next : undefined;
      setOutcome(next);
      announce(`${actionOf(next.approval, texts)}. ${outcomeText(next, texts)}`);
    },
    [announce, strings],
  );

  const accept = useCallback(
    (next: AppApproval[]) => {
      const before = known.current;
      known.current = next;
      setList(next);
      setError(undefined);
      // What waited already when the app opened is the number on the tab.
      const fresh = before
        ? next.filter(({ id, can_approve }) => can_approve && !before.some((other) => other.id === id))
        : [];
      if (fresh.length > 0) {
        const texts = strings.current.approvals;
        void Haptics.notificationAsync(Haptics.NotificationFeedbackType.Warning);
        announce(`${texts.title(fresh.length)}: ${fresh.map((approval) => actionOf(approval, texts)).join(', ')}`);
      }
      const said = awaiting.current;
      if (!said) return;
      const now = next.find(({ id }) => id === said.approval.id);
      const tells: Outcome = !now
        ? { approval: said.approval, refused: 'missing' }
        : now.status === 'pending'
          ? { approval: now, refused: 'waiting' }
          : { approval: now };
      // The same state again is not said again.
      if (tells.refused !== said.refused || tells.approval.status !== said.approval.status) conclude(tells);
    },
    [announce, conclude, strings],
  );

  const ask = useCallback(
    async (say: boolean) => {
      const counts = question();
      try {
        const next = await client.approvals();
        if (!counts()) return;
        // Only what the core answers now frees a request, never the list as this phone keeps it.
        setLocked((ids) => new Set([...ids].filter((id) => next.find((other) => other.id === id)?.status !== 'pending')));
        accept(next);
      } catch (cause) {
        const code = handle(cause);
        if (!counts()) return;
        setError(code);
        if (say) announce(strings.current.errors[code]);
      }
    },
    [client, question, accept, handle, announce, strings],
  );

  usePolling(useCallback(() => ask(false), [ask]));
  const { run: refresh, running: loading } = useSingleRun(useCallback(() => ask(true), [ask]));

  /**
   * What to say when the core or the last list refuses a decision. If an earlier one about the same
   * request got no answer, only the list can say what that one did.
   */
  const refuse = useCallback((approval: AppApproval, refused: NonNullable<Outcome['refused']>): Outcome => {
    if (!doubted.current.has(approval.id)) return { approval, refused };
    const listed = known.current?.find(({ id }) => id === approval.id);
    return listed && !isOpen(listed) ? { approval: listed } : { approval, refused: 'earlier' };
  }, []);

  const send = useCallback(
    async (approval: AppApproval, approve: boolean) => {
      // The question can stay open for long. It is about this request and never about a newer one.
      if (known.current?.find(({ id }) => id === approval.id)?.status !== 'pending') {
        conclude(refuse(approval, 'closed'));
        return ask(false);
      }
      sent.current += 1;
      setDeciding(approval.id);
      setOutcome(undefined);
      awaiting.current = undefined;
      let next: Outcome;
      try {
        next = { approval: await client.decide(approval.id, approve) };
      } catch (cause) {
        handle(cause);
        const refused = refusalOf(cause);
        // The core also answers 404 if one of the people was removed while the call ran.
        const unknown = refused === 'unknown' || refused === 'missing';
        next = unknown ? { approval, refused } : refuse(approval, refused);
        if (unknown) doubted.current.add(approval.id);
        // Also after a refusal that leaves the first decision open.
        if (doubted.current.has(approval.id)) setLocked((ids) => new Set(ids).add(approval.id));
      }
      // If the phone is being unpaired, this is only shown: it may stay paired after all.
      // A list that was asked for before may still show the request as waiting.
      outdate();
      setDeciding(undefined);
      const went = !next.refused && isDone(next.approval);
      if (active()) void Haptics.notificationAsync(Haptics.NotificationFeedbackType[went ? 'Success' : 'Error']);
      conclude(next);
      if (!next.refused) {
        accept(known.current.map((other) => (other.id === approval.id ? next.approval : other)));
      }
      if (active()) await ask(false);
    },
    [client, active, handle, refuse, conclude, accept, ask, outdate],
  );

  const decide = useCallback(
    (approval: AppApproval, approve: boolean) => {
      const { approvals: texts, common } = strings.current;
      const kind = approve ? 'approve' : isOwn(approval, person.id) ? 'withdraw' : 'deny';
      // A second tap can open the same question twice. Only the first answer counts.
      const before = sent.current;
      const reason = reasonOf(approval, texts);
      const lines = [
        actionOf(approval, texts),
        ...inShort(approval, texts).map(({ label, value }) => `${label}: ${value}`),
        ...(approval.arguments === null ? [texts.hidden] : []),
        `${texts.asker}: ${approval.requester.name || texts.gone}`,
        ...(reason && isObscure(approval) ? [reason] : []),
      ];
      Alert.alert(texts.confirm[kind], lines.join('\n'), [
        { text: common.cancel, style: 'cancel' },
        {
          text: texts[kind],
          style: approve ? 'default' : 'destructive',
          onPress: () => {
            if (active() && sent.current === before) void send(approval, approve);
          },
        },
      ]);
    },
    [person.id, active, send, strings],
  );

  const dismiss = useCallback(() => {
    awaiting.current = undefined;
    setOutcome(undefined);
  }, []);

  const value = useMemo<Approvals>(
    () => ({
      list,
      waiting: list?.filter(({ can_approve }) => can_approve).length ?? 0,
      error,
      refresh,
      loading,
      decide,
      deciding,
      locked,
      outcome,
      dismiss,
    }),
    [list, error, refresh, loading, decide, deciding, locked, outcome, dismiss],
  );
  return <ApprovalsContext.Provider value={value}>{children}</ApprovalsContext.Provider>;
}
