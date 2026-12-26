/**
 * Due reminders while the app is open. The app asks the core every few seconds for the
 * person's outbox, shows it and acknowledges exactly the entries that were on the screen.
 * Push notifications while the app is closed need the push gateway, which is not built yet
 * (see docs/phone.md and docs/delivery.md).
 */
import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react';
import * as Haptics from 'expo-haptics';
import type { AppNotification } from '@pebbo/contracts';
import type { ErrorCode } from './errors';
import { useLatestStrings } from './i18n';
import { useNewestAnswer, usePolling } from './polling';
import { useSession } from './session';

interface Notifications {
  /** Due and not yet acknowledged. */
  pending: AppNotification[];
  acknowledge(): void;
  /** Why the last acknowledgement did not count. The reminders stay. */
  problem: ErrorCode | undefined;
  /** Whether the last question reached the core. `true` until one failed. */
  reachable: boolean;
}

const NotificationsContext = createContext<Notifications>({ pending: [], acknowledge: () => undefined, problem: undefined, reachable: true });

export const useNotifications = () => useContext(NotificationsContext);

export function NotificationsProvider({ children }: { children: ReactNode }) {
  const { client, active, handle, announce } = useSession();
  const strings = useLatestStrings();
  const [pending, setPending] = useState<AppNotification[]>([]);
  const [reachable, setReachable] = useState(true);
  const [problem, setProblem] = useState<ErrorCode>();
  const known = useRef(new Set<number>());
  const connected = useRef(true);
  const { question } = useNewestAnswer(active);

  const poll = useCallback(async () => {
    const counts = question();
    try {
      const due = await client.notifications();
      if (!counts()) return;
      const fresh = due.filter((notification) => !known.current.has(notification.id));
      if (fresh.length > 0) {
        void Haptics.notificationAsync(Haptics.NotificationFeedbackType.Warning);
        announce(`${strings.current.due.title(fresh.length)}: ${fresh.map((notification) => notification.text).join(', ')}`);
      }
      known.current = new Set(due.map((notification) => notification.id));
      setPending(due);
      connected.current = true;
      setReachable(true);
    } catch (error) {
      const code = handle(error);
      if (!counts()) return;
      const lost = code === 'offline' || code === 'timeout' || code === 'stranger';
      // Said once, not every few seconds.
      if (lost && connected.current) announce(strings.current.errors[code]);
      connected.current = !lost;
      setReachable(!lost);
    }
  }, [client, question, handle, announce, strings]);

  usePolling(poll);

  const acknowledge = useCallback(() => {
    // Only what the person saw: an entry that arrived since, or whose answer got lost on
    // the way here, stays in the outbox.
    if (pending.length === 0) return;
    setPending([]);
    setProblem(undefined);
    client.acknowledge(pending.map((notification) => notification.id)).catch((error: unknown) => {
      const code = handle(error);
      if (!active()) return;
      // Nobody knows that the core heard it, so they are back at once. The next question tells.
      setPending((now) => [...pending.filter(({ id }) => !now.some((other) => other.id === id)), ...now]);
      setProblem(code);
      announce(strings.current.errors[code]);
    });
  }, [client, pending, active, handle, announce, strings]);

  const value = useMemo(() => ({ pending, acknowledge, problem, reachable }), [pending, acknowledge, problem, reachable]);
  return <NotificationsContext.Provider value={value}>{children}</NotificationsContext.Provider>;
}
