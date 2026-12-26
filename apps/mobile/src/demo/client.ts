/**
 * The made-up Pebbo of the demo mode (decision 162). It stands where the client for the core stands
 * in a paired app, so every screen works with it unchanged. It keeps everything in memory, answers
 * at once and is given neither `fetch` nor a store, so it cannot reach a network, an address or a token.
 */
import type { AppApproval, AppListEntry, AppMemory, AppNotification, AppReminder, AppRoutine, ChatResponse, DeliverySettings, DeliveryView } from '@pebbo/contracts';
import type { DataClient } from '../api/client';
import type { Strings } from '../i18n/de';
import { demoVoice } from './voice';

type Demo = Strings['demo'];

interface Reminder {
  id: number;
  text: keyof Demo['reminders'];
  dueAt: number;
}

interface Memory {
  id: number;
  text: keyof Demo['memories'];
  kind: AppMemory['kind'];
  source: string;
  written?: string;
}

export const PERSON_ID = 0;
/** As long as a real request waits. The demo's own never runs out, it is offered again. */
const APPROVAL_SECONDS = 5 * 60;
/**
 * Soon enough that someone looking around sees a reminder become due. The app asks every 15 seconds
 * (`POLL_MS`), so it appears with the second question, about 15 seconds after the start.
 */
export const FIRST_DUE_MS = 10_000;

const HOUSEHOLD_QUIET = { start: '22:00', end: '07:00' };

/** Tomorrow at a full hour on the phone's own clock, in milliseconds. */
function tomorrowAt(hour: number): number {
  const day = new Date();
  day.setDate(day.getDate() + 1);
  return day.setHours(hour, 0, 0, 0);
}

/** The same sentence, however it was capitalised or ended. */
const plain = (text: string) => text.trim().replace(/[.!?\s]+$/, '').toLowerCase();

/** `strings` gives the texts of the moment, so the made-up entries follow the language of the app. */
export function createDemoClient(strings: () => Strings): DataClient {
  let lastId = 0;
  const nextId = () => (lastId += 1);
  let reminders: Reminder[] = [
    { id: nextId(), text: 'water', dueAt: Date.now() + FIRST_DUE_MS },
    { id: nextId(), text: 'plants', dueAt: tomorrowAt(18) },
  ];
  let memories: Memory[] = [
    { id: nextId(), text: 'tea', kind: 'preference', source: 'told' },
    { id: nextId(), text: 'birds', kind: 'fact', source: 'learned' },
  ];

  let routines: { id: number; text: keyof Demo['routines']; status: 'active' | 'paused'; ranAt?: number }[] = [
    { id: nextId(), text: 'morning', status: 'active', ranAt: tomorrowAt(7) - 24 * 60 * 60 * 1000 },
    { id: nextId(), text: 'plants', status: 'paused' },
  ];

  type Note = Pick<AppListEntry, 'id' | 'kind' | 'due' | 'done'> & { text: Exclude<keyof Demo['lists'], 'name'>; written?: string };
  let notes: Note[] = [
    { id: nextId(), kind: 'list', text: 'bread', due: null, done: false },
    { id: nextId(), kind: 'list', text: 'apples', due: null, done: true },
    { id: nextId(), kind: 'task', text: 'books', due: null, done: false },
  ];
  const note = ({ id, kind, text, due, done, written }: Note): AppListEntry => ({
    id,
    version: '',
    kind,
    list: kind === 'list' ? strings().demo.lists.name : '',
    text: written ?? strings().demo.lists[text],
    due,
    done,
    source: 'app',
    created_at: 0,
  });

  const asked = Date.now() / 1000;
  let decided: { status: AppApproval['status']; at: number } | undefined;
  let settings: DeliverySettings = {
    speak: true,
    quiet: { mode: 'household', ...HOUSEHOLD_QUIET },
    escalate_seconds: 180,
    away: false,
    away_until: null,
  };

  function approval(): AppApproval {
    const { device, room, asker } = strings().demo.approval;
    const requester = { id: PERSON_ID + 1, name: asker };
    const now = decided?.at ?? Date.now() / 1000;
    const round = Math.floor((now - asked) / APPROVAL_SECONDS);
    return {
      id: 1,
      tool: 'demo_HassTurnOff',
      source: 'mcp:demo',
      arguments: decided ? {} : { name: device },
      targets: [{ name: device, domain: 'lock', area: room, kind: '' }],
      policy: 'owner',
      reason: 'guarded device',
      origin: 'voice',
      actor: requester,
      requester,
      approver: { id: PERSON_ID, name: strings().demo.person },
      status: decided?.status ?? 'pending',
      outcome: decided?.status === 'done' ? 'done' : '',
      created_at: asked + round * APPROVAL_SECONDS,
      expires_at: asked + (round + 1) * APPROVAL_SECONDS,
      decided_at: decided?.at ?? null,
      can_approve: !decided,
      can_deny: !decided,
    };
  }

  function delivery(change: Partial<DeliverySettings> = {}): DeliveryView {
    settings = { ...settings, ...change };
    if (settings.away_until !== null && settings.away_until * 1000 <= Date.now()) {
      settings = { ...settings, away: false, away_until: null };
    }
    return { settings, presence: { place: settings.away ? 'away' : 'unknown', signals: [] }, urgent_reminders: [] };
  }

  const isDue = ({ dueAt }: Reminder) => dueAt <= Date.now();
  const today = () => reminders.filter(({ dueAt }) => dueAt < tomorrowAt(0));
  const open = () => reminders.filter((reminder) => !isDue(reminder)).sort((a, b) => a.dueAt - b.dueAt);
  const shown = ({ id, text, dueAt }: Reminder) => ({
    id,
    text: strings().demo.reminders[text],
    due_at: dueAt / 1000,
    due_text: '',
  });

  const routine = ({ id, text, status, ranAt }: (typeof routines)[number]): AppRoutine => ({
    id,
    version: '',
    ...strings().demo.routines[text],
    person: { id: PERSON_ID, name: strings().demo.person },
    status,
    resume: 'allowed',
    last_run: ranAt !== undefined && ranAt <= Date.now() ? { started_at: ranAt / 1000, result: 'done' } : null,
  });

  function example(answer: string, ...actions: string[]): ChatResponse {
    return { answer: strings().demo.answers.example(answer), emotion: 'happy', actions };
  }

  function chat(message: string): ChatResponse {
    const { chat: texts, demo } = strings();
    const { answers } = demo;
    const [agenda, parcel, coffee] = texts.suggestions;
    switch (plain(message)) {
      case plain(agenda): {
        const tasks = today().map((reminder) => demo.reminders[reminder.text]);
        return example(tasks.length > 0 ? answers.today(tasks.join(', ')) : answers.nothingToday);
      }
      case plain(parcel):
        if (open().some(({ text }) => text === 'parcel')) return example(answers.parcelKnown);
        reminders = [...reminders, { id: nextId(), text: 'parcel', dueAt: tomorrowAt(8) }];
        return example(answers.parcel, answers.parcelDone);
      case plain(coffee):
        if (memories.some(({ text }) => text === 'coffee')) return example(answers.coffeeKnown);
        memories = [...memories, { id: nextId(), text: 'coffee', kind: 'preference', source: 'told' }];
        return example(answers.coffee, answers.coffeeDone);
      default:
        return { answer: answers.other(agenda, parcel, coffee), emotion: 'embarrassed', actions: [] };
    }
  }

  return {
    chat: async ({ text }) => chat(text),
    reminders: async () => open().map((reminder): AppReminder => ({ ...shown(reminder), person_id: PERSON_ID })),
    cancelReminder: async (id) => {
      reminders = reminders.filter((reminder) => reminder.id !== id);
    },
    memories: async () =>
      memories.map(
        ({ id, text, kind, source, written }): AppMemory => ({
          id,
          version: '',
          person_id: PERSON_ID,
          kind,
          text: written ?? strings().demo.memories[text],
          source,
          created_at: 0,
        }),
      ),
    deleteMemory: async (id) => {
      memories = memories.filter((memory) => memory.id !== id);
    },
    changeMemory: async ({ id }, text) => {
      memories = memories.map((memory) => (memory.id === id ? { ...memory, written: text } : memory));
    },
    notifications: async () =>
      reminders.filter(isDue).map((reminder): AppNotification => ({ ...shown(reminder), kind: 'reminder' })),
    acknowledge: async (ids) => {
      reminders = reminders.filter(({ id }) => !ids.includes(id));
    },
    approvals: async () => [approval()],
    decide: async (_id, approve) => {
      decided ??= { status: approve ? 'done' : 'denied', at: Date.now() / 1000 };
      return approval();
    },
    routines: async () => routines.map(routine),
    setRoutine: async ({ id }, status) => {
      routines = routines.map((entry) => (entry.id === id ? { ...entry, status } : entry));
      return routine(routines.find((entry) => entry.id === id)!);
    },
    deleteRoutine: async ({ id }) => {
      routines = routines.filter((entry) => entry.id !== id);
    },
    lists: async () => notes.map(note),
    changeListEntry: async ({ id }, { text, due, done }) => {
      const changes = { ...(text !== undefined && { written: text }), ...(due !== undefined && { due }), ...(done !== undefined && { done }) };
      notes = notes.map((entry) => (entry.id === id ? { ...entry, ...changes } : entry));
      return note(notes.find((entry) => entry.id === id)!);
    },
    removeListEntry: async ({ id }) => {
      notes = notes.filter((entry) => entry.id !== id);
    },
    delivery: async () => delivery(),
    changeDelivery: async ({ quiet, ...change }) => {
      if (!quiet) return delivery(change);
      const hours = { household: HOUSEHOLD_QUIET, off: { start: null, end: null } };
      return delivery({ ...change, quiet: quiet.mode === 'own' ? quiet : { mode: quiet.mode, ...hours[quiet.mode] } });
    },
    setAway: async ({ away, minutes }) =>
      delivery({ away, away_until: away && minutes ? Date.now() / 1000 + minutes * 60 : null }),
    ...demoVoice(),
  };
}
