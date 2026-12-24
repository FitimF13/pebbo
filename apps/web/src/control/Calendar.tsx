import { useState } from 'react';
import { useI18n } from '../i18n';
import type { Person } from './api';
import { calendarApi, type CalendarOccurrence, type CalendarSource } from './calendarApi';
import { OwnerField, ownerName } from './owner';
import { ActionButton, Badge, CoreMessage, Entry, FaceNote, Field, FormCard, Panel, RemoveButton, Switch } from './ui';
import { useResource, type Run } from './useResource';

const REFRESH_MS = 4000;

const readCalendar = async () => {
  const [events, sources] = await Promise.all([calendarApi.events(), calendarApi.sources()]);
  return { events, sources };
};

/** Today as a date input wants it, in local time. */
function today(): string {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
}

/** Pebbo's local calendar for the next two weeks and read-only ICS subscriptions. */
export function Calendar({ people }: { people: Person[] }) {
  const { t } = useI18n();
  const resource = useResource(readCalendar, REFRESH_MS);
  return (
    <Panel area={t.control.sections.calendar.label} resource={resource}>
      {({ events, sources }) => (
        <>
          <Agenda events={events} people={people} run={resource.run} />
          <EventForm people={people} run={resource.run} />
          <section className="group" aria-label={t.calendar.sources}>
            <h2>{t.calendar.sources}</h2>
            {sources.length === 0 ? (
              <p className="group-empty">{t.calendar.noSources}</p>
            ) : (
              <ul className="entries">
                {sources.map((source) => (
                  <SourceEntry key={source.id} source={source} owner={ownerName(people, source.person_id, t)} run={resource.run} />
                ))}
              </ul>
            )}
            <SourceForm people={people} run={resource.run} />
          </section>
        </>
      )}
    </Panel>
  );
}

function Agenda({ events, people, run }: { events: CalendarOccurrence[]; people: Person[]; run: Run }) {
  const { t, format } = useI18n();
  if (events.length === 0) {
    return (
      <FaceNote face="happy" title={t.calendar.emptyTitle}>
        {t.calendar.empty}
      </FaceNote>
    );
  }
  // A browser can be in a different zone from the household that entered the appointment.
  const timeZone = events.find((event) => event.time_zone)?.time_zone ?? undefined;
  const dayFormat = new Intl.DateTimeFormat(format.locale, { timeZone, weekday: 'long', day: 'numeric', month: 'long' });
  const timeFormat = new Intl.DateTimeFormat(format.locale, { timeZone, hour: '2-digit', minute: '2-digit' });
  const days = new Map<string, CalendarOccurrence[]>();
  for (const event of events) {
    const title = event.time_zone ? dayFormat.format(event.start * 1000) : format.day(event.start);
    const items = days.get(title) ?? [];
    items.push(event);
    days.set(title, items);
  }
  return Array.from(days, ([title, items]) => (
    <section key={title} className="group" aria-label={t.calendar.day(title)}>
      <h2>{title}</h2>
      <ul className="entries">
        {items.map((event) => {
          const time = event.time_zone ? timeFormat.format(event.start * 1000) : format.time(event.start);
          const details = [
            ownerName(people, event.person_id, t),
            ...(event.start_offset ? [`UTC${event.start_offset}`] : []),
            ...(event.recurring ? [t.calendar.recurring] : []),
            ...(event.source_id === null ? [] : [t.calendar.subscribed]),
          ];
          return (
            <Entry
              key={`${event.event_id}-${event.start}`}
              mark={<span className="when">{event.all_day ? t.calendar.allDay : time}</span>}
              title={event.title}
              actions={
                event.source_id === null && (
                  <RemoveButton
                    label={t.common.delete}
                    item={event.title}
                    question={t.calendar.deleteQuestion(event.title)}
                    onRemove={() => run(() => calendarApi.deleteEvent(event.event_id), t.common.deleted)}
                  />
                )
              }
            >
              <p className="entry-meta">{details.join(' · ')}</p>
            </Entry>
          );
        })}
      </ul>
    </section>
  ));
}

function EventForm({ people, run }: { people: Person[]; run: Run }) {
  const { t } = useI18n();
  const [owner, setOwner] = useState<number | null>(people[0]?.id ?? null);
  const [title, setTitle] = useState('');
  const [date, setDate] = useState(today);
  const [time, setTime] = useState('');
  return (
    <FormCard
      title={t.calendar.addTitle}
      submit={t.calendar.submit}
      ready={title.trim() !== '' && date !== ''}
      onSubmit={() =>
        run(() => calendarApi.addEvent(owner, title.trim(), time ? `${date}T${time}` : date), t.calendar.added(title.trim()))
      }
      onDone={() => setTitle('')}
    >
      <Field label={t.calendar.what} grow>
        <input value={title} onChange={(event) => setTitle(event.target.value)} maxLength={200} placeholder={t.calendar.whatExample} />
      </Field>
      <OwnerField people={people} value={owner} onChange={setOwner} />
      <Field label={t.calendar.date}>
        <input type="date" value={date} onChange={(event) => setDate(event.target.value)} />
      </Field>
      <Field label={t.calendar.time} hint={t.calendar.timeHint}>
        <input type="time" value={time} onChange={(event) => setTime(event.target.value)} />
      </Field>
    </FormCard>
  );
}

function SourceEntry({ source, owner, run }: { source: CalendarSource; owner: string; run: Run }) {
  const { t, format } = useI18n();
  const [read, setRead] = useState<number>();
  const name = source.name || source.host;
  const details = [
    source.host,
    source.external ? t.calendar.outside : t.calendar.inside,
    ...(source.last_synced_at ? [t.calendar.synced(format.ago(source.last_synced_at))] : []),
  ];
  return (
    <Entry
      title={name}
      badge={<Badge>{owner}</Badge>}
      actions={
        <>
          {source.external && (
            <Switch
              label={t.calendar.allowHost}
              item={source.host}
              checked={source.allow_external}
              onChange={(allowed) =>
                void run(
                  () => calendarApi.allowExternal(source.id, allowed),
                  allowed ? t.calendar.hostAllowed(source.host) : t.calendar.hostBlocked(source.host),
                )
              }
            />
          )}
          <ActionButton
            label={t.calendar.sync}
            item={name}
            disabled={source.external && !source.allow_external}
            onClick={() => void run(async () => setRead((await calendarApi.sync(source.id)).events))}
          />
          <RemoveButton
            label={t.common.remove}
            item={name}
            question={t.calendar.removeQuestion(name)}
            onRemove={() => run(() => calendarApi.deleteSource(source.id), t.common.removed)}
          />
        </>
      }
    >
      <p className="entry-meta">{details.join(' · ')}</p>
      {source.last_error && (
        <p className="entry-problem">
          {t.calendar.syncError} <CoreMessage text={source.last_error} />
        </p>
      )}
      <p className="entry-meta" role="status">
        {read !== undefined && t.calendar.syncedCount(read)}
      </p>
    </Entry>
  );
}

function SourceForm({ people, run }: { people: Person[]; run: Run }) {
  const { t } = useI18n();
  const [owner, setOwner] = useState<number | null>(null);
  const [name, setName] = useState('');
  const [url, setUrl] = useState('');
  return (
    <FormCard
      title={t.calendar.subscribeTitle}
      submit={t.calendar.subscribe}
      ready={url.trim() !== ''}
      onSubmit={() => run(() => calendarApi.addSource(owner, name.trim(), url.trim()), t.calendar.subscribedDone)}
      onDone={() => {
        setName('');
        setUrl('');
      }}
      note={<p className="hint">{t.calendar.hint}</p>}
    >
      <Field label={t.calendar.address} grow>
        <input value={url} onChange={(event) => setUrl(event.target.value)} inputMode="url" autoComplete="off" placeholder={t.calendar.addressExample} />
      </Field>
      <Field label={t.common.name}>
        <input value={name} onChange={(event) => setName(event.target.value)} maxLength={60} placeholder={t.calendar.sourceExample} />
      </Field>
      <OwnerField people={people} value={owner} onChange={setOwner} />
    </FormCard>
  );
}
