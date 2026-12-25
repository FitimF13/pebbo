import { useId, useState } from 'react';
import { useI18n, type Messages } from '../i18n';
import type { Format } from '../i18n/format';
import type { Person } from './api';
import { ownerName } from './owner';
import { providersApi, type Preview, type Provider, type ProviderRequest } from './providersApi';
import { ActionButton, Badge, Entry, Field, FormCard, Panel, RemoveButton, Switch } from './ui';
import { useResource, type Run } from './useResource';

const REFRESH_MS = 5000;
const DAILY_LIMIT = 10;
const MAX_DAILY_LIMIT = 200;

/** "1.4 s", or a dash while the question is under way. */
function duration({ seconds }: ProviderRequest, format: Format): string {
  if (seconds === null) return '–';
  return `${new Intl.NumberFormat(format.locale, { maximumFractionDigits: 1 }).format(seconds)} s`;
}

/** How it ended, with the status the provider answered if that was the reason. */
function outcomeText({ outcome, status }: ProviderRequest, t: Messages): string {
  const text = t.providers.outcomes[outcome];
  return outcome === 'answered' || status === null ? text : `${text} (${status})`;
}

/** Providers outside the home: all off until the owner adds one, switches it on and a person agrees. */
export function Providers({ people }: { people: Person[] }) {
  const { t } = useI18n();
  const resource = useResource(providersApi.list, REFRESH_MS);
  const [name, setName] = useState('');
  const [address, setAddress] = useState('');
  const [model, setModel] = useState('');
  const [showLog, setShowLog] = useState(false);

  return (
    <section className="group" aria-label={t.providers.title}>
      <h2>{t.providers.title}</h2>
      <p className="hint">{t.providers.intro}</p>
      <Panel area={t.providers.title} resource={resource}>
        {(providers) => (
          <>
            {providers.length === 0 ? (
              <p className="group-empty">{t.providers.empty}</p>
            ) : (
              <ul className="entries" aria-label={t.providers.list}>
                {providers.map((provider) => (
                  <ProviderEntry key={provider.id} provider={provider} people={people} run={resource.run} />
                ))}
              </ul>
            )}
            <FormCard
              title={t.providers.addTitle}
              submit={t.common.add}
              ready={name.trim() !== '' && address.trim() !== '' && model.trim() !== ''}
              onSubmit={() =>
                resource.run(() => providersApi.add(name.trim(), address.trim(), model.trim()), t.providers.added(name.trim()))
              }
              onDone={() => {
                setName('');
                setAddress('');
                setModel('');
              }}
              note={<p className="hint">{t.providers.hint}</p>}
            >
              <Field label={t.common.name}>
                <input value={name} onChange={(event) => setName(event.target.value)} maxLength={40} />
              </Field>
              <Field label={t.providers.address} grow>
                <input
                  value={address}
                  onChange={(event) => setAddress(event.target.value)}
                  inputMode="url"
                  autoComplete="off"
                  maxLength={200}
                  placeholder="https://provider.example/v1"
                />
              </Field>
              <Field label={t.providers.model}>
                <input value={model} onChange={(event) => setModel(event.target.value)} autoComplete="off" maxLength={120} />
              </Field>
            </FormCard>
            <div className="actions">
              <button type="button" className="button" aria-expanded={showLog} onClick={() => setShowLog(!showLog)}>
                {t.providers.log}
              </button>
            </div>
            {showLog && <RequestLog people={people} />}
          </>
        )}
      </Panel>
    </section>
  );
}

function ProviderEntry({ provider, people, run }: { provider: Provider; people: Person[]; run: Run }) {
  const { t, format } = useI18n();
  const [agreeing, setAgreeing] = useState(false);
  const { id, name, last_answer: answer, last_error: error } = provider;

  return (
    <Entry
      title={name}
      badge={<Badge tone={provider.enabled ? 'notice' : 'plain'}>{provider.enabled ? t.providers.on : t.providers.off}</Badge>}
      actions={
        <>
          <Switch
            label={t.providers.enabled}
            item={name}
            checked={provider.enabled}
            onChange={(enabled) =>
              void run(() => providersApi.enable(id, enabled), enabled ? t.providers.turnedOn(name) : t.providers.turnedOff(name))
            }
          />
          <RemoveButton
            label={t.common.remove}
            item={name}
            question={t.providers.removeQuestion(name)}
            onRemove={() => run(() => providersApi.remove(id), t.common.removed)}
          />
        </>
      }
    >
      <p className="entry-meta">{t.providers.destination(provider.base_url)}</p>
      <p className="entry-meta">{t.providers.modelLine(provider.model)}</p>
      {answer && <p className="entry-meta">{t.providers.lastAnswer(format.dateTime(answer.at), duration(answer, format))}</p>}
      {error && <p className="entry-problem">{t.providers.lastError(format.dateTime(error.at), outcomeText(error, t))}</p>}
      {provider.consents.length === 0 ? (
        <p className="entry-meta">{t.providers.nobody}</p>
      ) : (
        <ul className="provider-people" aria-label={t.providers.consentsFor(name)}>
          {provider.consents.map((consent) => {
            const person = ownerName(people, consent.person_id, t);
            return (
              <li key={consent.person_id}>
                <span>
                  <strong>{person}</strong> · {t.providers.agreedAt(format.dateTime(consent.agreed_at))} ·{' '}
                  {t.providers.used(consent.used_today, consent.daily_limit)}
                  {consent.locked && <span className="entry-problem"> {t.providers.locked}</span>}
                </span>
                <Switch
                  label={t.providers.byItself}
                  item={`${person}, ${name}`}
                  hint={t.providers.byItselfHint}
                  checked={consent.by_itself}
                  onChange={(byItself) =>
                    void run(
                      () => providersApi.letGoByItself(id, consent.person_id, byItself),
                      byItself ? t.providers.byItselfOn(person) : t.providers.byItselfOff(person),
                    )
                  }
                />
                <ActionButton
                  label={t.providers.withdraw}
                  item={`${person}, ${name}`}
                  // At once and without a question: nothing is lost that cannot be given again.
                  onClick={() => void run(() => providersApi.withdraw(id, consent.person_id), t.providers.withdrawn(person))}
                />
              </li>
            );
          })}
        </ul>
      )}
      <div className="actions">
        <ActionButton label={t.providers.agreeOpen} item={name} expanded={agreeing} onClick={() => setAgreeing(!agreeing)} />
      </div>
      {agreeing && <Agreement provider={provider} people={people} run={run} onDone={() => setAgreeing(false)} />}
    </Entry>
  );
}

/** First what the provider would get, then the consent. The core refuses one without the other. */
function Agreement({ provider, people, run, onDone }: { provider: Provider; people: Person[]; run: Run; onDone(): void }) {
  const { t } = useI18n();
  const adults = people.filter((person) => person.role !== 'child');
  const [question, setQuestion] = useState<string>(t.providers.exampleQuestion);
  const [preview, setPreview] = useState<Preview>();
  const [personId, setPersonId] = useState(adults[0]?.id ?? 0);
  const [key, setKey] = useState('');
  const [limit, setLimit] = useState(String(DAILY_LIMIT));
  const [byItself, setByItself] = useState(false);
  const contentId = useId();
  const dailyLimit = Number(limit);
  const person = ownerName(people, personId, t);

  async function show() {
    let shown: Preview | undefined;
    const worked = await run(async () => {
      shown = await providersApi.preview(provider.id, question.trim());
    }, t.providers.previewReady);
    setPreview(shown);
    return worked;
  }

  return (
    <>
      <FormCard title={t.providers.previewTitle} submit={t.providers.previewShow} ready={question.trim() !== ''} onSubmit={show}>
        <Field label={t.providers.question} grow>
          <input value={question} onChange={(event) => setQuestion(event.target.value)} autoComplete="off" maxLength={1000} />
        </Field>
      </FormCard>
      {preview && (
        <div className="provider-preview">
          <ul className="provider-ways" aria-label={t.providers.whatHappens}>
            <li>
              {t.providers.onRequest} <strong>{preview.on_request ? t.providers.goesOut : t.providers.staysHome}</strong>
            </li>
            <li>
              {t.providers.unasked} <strong>{preview.by_itself ? t.providers.goesOut : t.providers.staysHome}</strong>
            </li>
          </ul>
          {preview.reason !== 'general' && <p>{t.providers.reasons[preview.reason]}</p>}
          <p className="entry-meta" id={contentId}>
            {t.providers.contentFor(preview.url)}
          </p>
          <pre aria-labelledby={contentId}>{preview.content}</pre>
          <p className="hint">{t.providers.contentHint}</p>
        </div>
      )}
      {preview && (
        <FormCard
          title={t.providers.agreeTitle}
          submit={t.providers.agree}
          ready={personId !== 0 && key.trim() !== '' && Number.isInteger(dailyLimit) && dailyLimit >= 1 && dailyLimit <= MAX_DAILY_LIMIT}
          onSubmit={() =>
            run(
              () => providersApi.agree(provider.id, personId, key.trim(), preview.seen, dailyLimit, byItself),
              t.providers.agreed(person),
            )
          }
          onDone={onDone}
          note={<p className="hint">{t.providers.agreeHint}</p>}
        >
          <Field label={t.common.owner}>
            <select value={personId} onChange={(event) => setPersonId(Number(event.target.value))}>
              {adults.map((adult) => (
                <option key={adult.id} value={adult.id}>
                  {adult.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label={t.providers.key} grow>
            <input type="password" value={key} onChange={(event) => setKey(event.target.value)} autoComplete="off" maxLength={600} />
          </Field>
          <Field label={t.providers.limit}>
            <input type="number" value={limit} onChange={(event) => setLimit(event.target.value)} min={1} max={MAX_DAILY_LIMIT} />
          </Field>
          <Switch label={t.providers.byItself} hint={t.providers.byItselfHint} checked={byItself} onChange={setByItself} />
        </FormCard>
      )}
    </>
  );
}

/** Who asked, when, where, for how long and how it ended. What was asked is written down nowhere. */
function RequestLog({ people }: { people: Person[] }) {
  const { t, format } = useI18n();
  const resource = useResource(providersApi.requests, REFRESH_MS);
  return (
    <Panel area={t.providers.log} resource={resource}>
      {(requests) =>
        requests.length === 0 ? (
          <p className="group-empty">{t.providers.logEmpty}</p>
        ) : (
          <ul className="entries" aria-label={t.providers.log}>
            {requests.map((request, index) => (
              <Entry key={`${request.at}-${index}`} title={ownerName(people, request.person_id ?? 0, t)}>
                <p className="entry-meta">
                  {format.dateTime(request.at)} · {request.host} · {duration(request, format)} · {outcomeText(request, t)}
                </p>
              </Entry>
            ))}
          </ul>
        )
      }
    </Panel>
  );
}
