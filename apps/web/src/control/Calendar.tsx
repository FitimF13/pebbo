import { useCallback, useState } from 'react';
import { useI18n } from '../i18n';
import type { Person } from './api';
import { calendarApi, type CalendarOccurrence, type CalendarSource } from './calendarApi';
import { OwnerField, ownerName } from './owner';
import { ActionButton, Badge, CoreMessage, Entry, FaceNote, Field, FormCard, Panel, RemoveButton, Switch } from './ui';
import { useResource, type Run } from './useResource';

const REFRESH_MS = 4000;

/**
 * Pebbo's local calendar for the next two weeks or one selected day, and read-only ICS subscriptions.
 * All of it is in the household's time zone, because the browser can be in another one.
 */
export function Calendar({ people }: { people: Person[] }) {
  const { t } = useI18n();
  const [day, setDay] = useState('');
  const readCalendar = useCallback(async () => {
    const [zone, events, sources] = await Promise.all([calendarApi.zone(), calendarApi.events(day), calendarApi.sources()]);
    return { timeZone: zone.time_zone, events, sources, loadedDay: day };
  }, [day]);
  const resource = useResource(readCalendar, REFRESH_MS);
  return (
    <Panel area={t.control.sections.calendar.label} resource={resource}>
      {({ timeZone, events, sources, loadedDay }) => (
        <>
          {timeZone !== new Intl.DateTimeFormat().resolvedOptions().timeZone && (
            <p className="hint">{t.calendar.zone(timeZone)}</p>
          )}
          <Field label={t.calendar.showDay}>
            <input type="date" value={day} onChange={(event) => setDay(event.target.value)} />
          </Field>
          {loadedDay === day && (
            <Agenda events={events} timeZone={timeZone} people={people} run={resource.run} singleDay={!!day} />
          )}
          <EventForm timeZone={timeZone} people={people} run={resource.run} />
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

interface AgendaProps {
  events: CalendarOccurrence[];
  timeZone: string;
  people: Person[];
  run: Run;
  singleDay: boolean;
}

/** Day by day, each with its whole days first and then by the moment of the start. */
function Agenda({ events, timeZone, people, run, singleDay }: AgendaProps) {
  const { t, format } = useI18n(timeZone);
  if (events.length === 0) {
    return (
      <FaceNote face="happy" title={t.calendar.emptyTitle}>
        {singleDay ? t.calendar.emptyDay : t.calendar.empty}
      </FaceNote>
    );
  }
  const days = new Map<string, CalendarOccurrence[]>();
  // The core sends whole days first, also those after the next appointments.
  for (const event of [...events].sort((a, b) => a.start - b.start)) {
    const title = format.day(event.start);
    days.set(title, [...(days.get(title) ?? []), event]);
  }
  return Array.from(days, ([title, items]) => (
    <section key={title} className="group" aria-label={t.calendar.day(title)}>
      <h2>{title}</h2>
      <ul className="entries">
        {items.sort((a, b) => Number(b.all_day) - Number(a.all_day)).map((event) => {
          const details = [
            ownerName(people, event.person_id, t),
            ...(event.start_offset ? [t.calendar.offset(event.start_offset)] : []),
            ...(event.recurring ? [t.calendar.recurring] : []),
            ...(event.source_id === null ? [] : [t.calendar.subscribed]),
          ];
          return (
            <Entry
              key={`${event.event_id}-${event.start}`}
              mark={<span className="when">{event.all_day ? t.calendar.allDay : format.time(event.start)}</span>}
              title={event.title}
              actions={
                event.source_id === null && (
                  <RemoveButton
                    label={t.common.delete}
                    item={event.title}
                    question={event.recurring ? t.calendar.deleteSeriesQuestion(event.title) : t.calendar.deleteQuestion(event.title)}
                    onRemove={() => run(() => calendarApi.deleteEvent(event), t.common.deleted)}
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

function EventForm({ timeZone, people, run }: { timeZone: string; people: Person[]; run: Run }) {
  const { t, format } = useI18n(timeZone);
  const [owner, setOwner] = useState<number | null>(people[0]?.id ?? null);
  const [title, setTitle] = useState('');
  const [date, setDate] = useState(() => format.date(Date.now() / 1000));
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
          {t.calendar.syncError} <CoreMessage text={source.last_error} written="de" />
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
