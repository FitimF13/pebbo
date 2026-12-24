/**
 * Due reminders while the app is open. The app asks the core every few seconds for the
 * person's outbox, shows it and acknowledges exactly the entries that were on the screen.
 * Push notifications while the app is closed need the push gateway, which is not built yet
 * (see docs/phone.md and docs/delivery.md).
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { AppState } from 'react-native';
import * as Haptics from 'expo-haptics';
import type { AppNotification } from '@pebbo/contracts';
import { useLatestStrings } from './i18n';
import { useSession } from './session';

export const POLL_MS = 15_000;

interface Notifications {
  /** Due and not yet acknowledged. */
  pending: AppNotification[];
  acknowledge(): void;
  /** Whether the last question reached the core. `true` until one failed. */
  reachable: boolean;
}

const NotificationsContext = createContext<Notifications>({ pending: [], acknowledge: () => undefined, reachable: true });

export const useNotifications = () => useContext(NotificationsContext);

export function NotificationsProvider({ children }: { children: ReactNode }) {
  const { client, active, handle, announce } = useSession();
  const strings = useLatestStrings();
  const [pending, setPending] = useState<AppNotification[]>([]);
  const [reachable, setReachable] = useState(true);
  const known = useRef(new Set<number>());
  const connected = useRef(true);
  const asked = useRef(0);
  const answered = useRef(0);

  const poll = useCallback(async () => {
    const question = (asked.current += 1);
    // Coming back to the app asks again at once, so answers can overtake each other. A result counts
    // unless a newer question has its own already or the session has ended.
    const counts = () => {
      if (!active() || question < answered.current) return false;
      answered.current = question;
      return true;
    };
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
      const lost = code === 'offline' || code === 'timeout';
      // Said once, not every few seconds.
      if (lost && connected.current) announce(strings.current.errors[code]);
      connected.current = !lost;
      setReachable(!lost);
    }
  }, [client, active, handle, announce, strings]);

  useEffect(() => {
    let timer: ReturnType<typeof setInterval> | undefined;
    const start = () => {
      void poll();
      timer ??= setInterval(() => void poll(), POLL_MS);
    };
    const stop = () => {
      if (timer) clearInterval(timer);
      timer = undefined;
    };
    if (AppState.currentState === 'active') start();
    const subscription = AppState.addEventListener('change', (state) => (state === 'active' ? start() : stop()));
    return () => {
      stop();
      subscription.remove();
    };
  }, [poll]);

  const acknowledge = useCallback(() => {
    // Only what the person saw: an entry that arrived since, or whose answer got lost on
    // the way here, stays in the outbox.
    const shown = pending.map((notification) => notification.id);
    if (shown.length === 0) return;
    setPending([]);
    // If the core does not hear it, the next question brings the reminders back.
    client.acknowledge(shown).catch(handle);
  }, [client, pending, handle]);

  const value = useMemo(() => ({ pending, acknowledge, reachable }), [pending, acknowledge, reachable]);
  return <NotificationsContext.Provider value={value}>{children}</NotificationsContext.Provider>;
}
