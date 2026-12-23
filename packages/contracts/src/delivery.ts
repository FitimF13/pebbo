/**
 * Reminder delivery of the core (`/api/app/`, see core/src/pebbo/delivery and docs/delivery.md):
 * the phone outbox, the person's own delivery settings and what Pebbo knows about where they are.
 * Every route acts for the person of the phone's token only.
 */
import type { AppNotification } from './phone';

/** `GET /api/app/notifications`: a due reminder in the person's phone outbox. */
export interface OutboxItem extends AppNotification {
  urgent: boolean;
  /** Pebbo already said it out loud and nobody answered. */
  spoken: boolean;
  /** Unix time since when it waits in the outbox. */
  queued_at: number;
}

/**
 * `POST /api/app/notifications/ack`: what the phone showed. A phone can only acknowledge
 * entries it was given, and an acknowledged entry is gone for every phone of the person.
 * `until` is the older form: everything this phone was given that was due up to that time.
 */
export type AcknowledgeRequest = { ids: number[] } | { until: number };

export type QuietMode = 'household' | 'own' | 'off';

export interface DeliverySettings {
  /** Whether Pebbo may say this person's reminders out loud at all. */
  speak: boolean;
  /** The quiet hours that apply, as "HH:MM". Both are `null` with mode "off". */
  quiet: { mode: QuietMode; start: string | null; end: string | null };
  /** Seconds a spoken reminder waits for an answer before it also goes to the phone. */
  escalate_seconds: number;
  away: boolean;
  /** Unix time at which the away switch turns itself off, `null` if it stays on. */
  away_until: number | null;
}

/** `PUT /api/app/delivery/settings`: only the given fields change. */
export interface DeliverySettingsChange {
  speak?: boolean;
  quiet?: { mode: 'household' | 'off' } | { mode: 'own'; start: string; end: string };
  /** 30 to 3600. */
  escalate_seconds?: number;
}

/** `PUT /api/app/delivery/away`. With `minutes` (1 to 20160) the switch turns itself off. */
export interface AwayChange {
  away: boolean;
  minutes?: number;
}

export type Place = 'near' | 'home' | 'away' | 'unknown';
export type PresenceSource = 'voice' | 'app_home' | 'app_remote' | 'away_switch';

export interface Presence {
  place: Place;
  /** The recent signals, newest first. Nothing older is kept. */
  signals: { source: PresenceSource; minutes_ago: number }[];
}

/** `GET /api/app/delivery`, also the answer of both `PUT` routes. */
export interface DeliveryView {
  settings: DeliverySettings;
  presence: Presence;
  /** Ids of the person's open reminders that are marked urgent. */
  urgent_reminders: number[];
}

/** `PUT /api/app/reminders/{id}/urgent` `{urgent}`, for a reminder that is not due yet. */
export interface UrgentChange {
  urgent: boolean;
}

export interface UrgentReminder {
  id: number;
  urgent: boolean;
}
