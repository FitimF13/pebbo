import type { AppApproval, ApprovalPerson, ApprovalTarget } from '@pebbo/contracts';
import { useEffect, useId, useLayoutEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import { focusSectionTitle } from '../focus';
import { errorMessage, useI18n, type Messages } from '../i18n';
import { addressOf } from '../route';
import { exact, isRounded, resultOf, stateOf, textFor, visible, type ShownState } from './approvalState';
import { isOpen } from './approvalsApi';
import { useSettling } from './decisions';
import { isRepeat, useShell } from './shell';
import { ActionButton, ActionError, Badge, Entry, FaceNote, Panel, type Tone } from './ui';
import type { ApprovalsState } from './useApprovals';

const TONES: Record<ShownState, Tone> = {
  pending: 'notice',
  executing: 'notice',
  done: 'good',
  failed: 'bad',
  unknown: 'bad',
  denied: 'plain',
  revoked: 'plain',
  expired: 'plain',
  invalid: 'plain',
  other: 'bad',
};

/** The time in seconds, which goes on also while the core does not answer. */
function useNow(): number {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const interval = window.setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => window.clearInterval(interval);
  }, []);
  return now;
}

interface NoticeProps {
  approvals: ApprovalsState;
  /** The requests themselves are on the page, so this is only for screen readers. */
  here: boolean;
  /** The page already says that the core does not answer. */
  silent: boolean;
}

/** Says in every section that requests wait, without names or contents. It leads there and decides nothing. */
export function ApprovalNotice({ approvals: { current, resource }, here, silent }: NoticeProps) {
  const { t } = useI18n();
  const now = useNow();
  const waiting = current?.filter((request) => request.can_approve && isOpen(request, now)) ?? [];
  const newest = waiting.reduce<AppApproval | undefined>((last, next) => (last && last.created_at >= next.created_at ? last : next), undefined);
  const unknown = resource.loadError !== undefined && !silent && !here;
  const text = waiting.length > 0 ? t.approvals.waiting(waiting.length) : unknown ? t.approvals.waitingUnknown : '';
  const linked = text !== '' && !here;
  // The link goes with the last request, also by the clock alone. React reports no blur then.
  const focused = useRef(false);
  useLayoutEffect(() => {
    if (linked || !focused.current) return;
    focused.current = false;
    if (!document.activeElement || document.activeElement === document.body) focusSectionTitle();
  }, [linked]);
  return (
    <div className={linked ? 'request approval-notice' : 'visually-hidden'}>
      {/* It stays on the page, because screen readers miss a region that is only just added. */}
      <p role="status">
        {/* A new element for a new request, so it is read out also when the number stays the same. */}
        <span key={newest?.id ?? 0}>{text}</span>
      </p>
      {linked && (
        <a className="button" href={addressOf('approvals')} onFocus={() => (focused.current = true)} onBlur={() => (focused.current = false)}>
          {t.routines.toApprovals}
        </a>
      )}
    </div>
  );
}

/** Decisions without a clear or a good answer, in every section, each until it is closed or settled. */
export function ApprovalProblems({ approvals: { problems, nameOf, dismiss }, here }: Pick<NoticeProps, 'approvals' | 'here'>) {
  const { language, t } = useI18n();
  return [...problems].map(
    ([id, { kind, error, hidden }]) =>
      !hidden && (
        <ActionError
          key={id}
          area={nameOf(id)}
          message={kind === 'refused' ? errorMessage(language, t, error) : { kind: 'generic', text: t.approvals[kind] }}
          onDismiss={() => dismiss(id)}
        >
          {!here && (
            <>
              {' '}
              <a href={addressOf('approvals')}>{t.routines.toApprovals}</a>
            </>
          )}
        </ActionError>
      ),
  );
}

/** Requests for an approval: which ones wait, one of them in detail with yes and no, and what became of the others. */
export function Approvals({ approvals, above }: { approvals: ApprovalsState; above: string }) {
  const { t } = useI18n();
  return (
    <Panel area={t.control.sections.approvals.label} resource={approvals.resource}>
      {(requests) => <Requests requests={requests} approvals={approvals} above={above} />}
    </Panel>
  );
}

interface RequestsProps {
  requests: AppApproval[];
  approvals: ApprovalsState;
  /** Changes when something above this section comes, goes or changes. */
  above: string;
}

function Requests({ requests, approvals, above }: RequestsProps) {
  const { t, format } = useI18n();
  const { holdFocus } = useShell();
  const [chosen, setChosen] = useState<number>();
  const opener = useRef<Element | null>(null);
  // What expires first comes first, so a new request never moves the others.
  const open = requests
    .filter(({ status }) => status === 'pending' || status === 'executing')
    .sort((a, b) => a.expires_at - b.expires_at || a.id - b.id);
  const closed = requests.filter((request) => !open.includes(request));
  const isUnclear = (id: number) => approvals.problems.get(id)?.kind === 'unclear';

  const toggle = (id: number) => {
    opener.current = document.activeElement;
    setChosen(chosen === id ? undefined : id);
  };
  const close = () => {
    const settleFocus = holdFocus({ from: opener.current?.isConnected ? opener.current : undefined });
    setChosen(undefined);
    settleFocus();
  };

  return (
    <>
      {open.length === 0 ? (
        chosen === undefined && (
          <FaceNote face="curious" title={t.approvals.emptyTitle}>
            {t.approvals.empty}
          </FaceNote>
        )
      ) : (
        <section className="group" aria-label={t.approvals.open}>
          <h2>{t.approvals.open}</h2>
          <ul className="entries">
            {open.map((request) => (
              <Row
                key={request.id}
                request={request}
                name={approvals.nameOf(request.id)}
                meta={t.approvals.until(format.time(request.expires_at))}
                result={isUnclear(request.id) ? t.approvals.unclearRow : undefined}
                actions={
                  <ActionButton
                    label={t.approvals.look}
                    item={t.approvals.item(approvals.nameOf(request.id), visible(request.tool))}
                    expanded={chosen === request.id}
                    onClick={() => toggle(request.id)}
                  />
                }
              />
            ))}
          </ul>
        </section>
      )}
      {chosen !== undefined && (
        <Details
          key={chosen}
          id={chosen}
          request={requests.find((request) => request.id === chosen)}
          approvals={approvals}
          place={JSON.stringify([above, open.map((request) => [request.id, stateOf(request), isUnclear(request.id)])])}
          onClose={close}
        />
      )}
      {closed.length > 0 && (
        <section className="group" aria-label={t.approvals.recent}>
          <h2>{t.approvals.recent}</h2>
          <ul className="entries">
            {closed.map((request) => (
              <Row
                key={request.id}
                request={request}
                name={approvals.nameOf(request.id)}
                meta={t.approvals.closedAt(format.dateTime(request.decided_at ?? request.created_at))}
                result={resultOf(request, t)}
              />
            ))}
          </ul>
        </section>
      )}
      <p className="hint">{t.approvals.hint}</p>
    </>
  );
}

interface RowProps {
  request: AppApproval;
  name: string;
  meta: string;
  result?: string | undefined;
  actions?: ReactNode;
}

/** One request in a list. People, devices and arguments are only in the details. */
function Row({ request, name, meta, result, actions }: RowProps) {
  const { t } = useI18n();
  const state = stateOf(request);
  return (
    <Entry title={t.approvals.item(name, visible(request.tool))} badge={<Badge tone={TONES[state]}>{t.approvals.states[state]}</Badge>} actions={actions}>
      <p className="entry-meta">{meta}</p>
      {result && <p className="entry-meta">{result}</p>}
    </Entry>
  );
}

interface DetailsProps {
  id: number;
  /** Missing once the core no longer has it. */
  request: AppApproval | undefined;
  approvals: ApprovalsState;
  /** Changes when something above changes, which may move this. */
  place: string;
  onClose(): void;
}

/** Everything the core says about one request, and the decision if it can be made now. */
function Details({ id, request, approvals, place, onClose }: DetailsProps) {
  const { t } = useI18n();
  const now = useNow();
  const [scopeId, stateId] = [useId(), useId()];
  const region = useRef<HTMLElement>(null);
  /** What has the focus in here. React reports no blur when it removes that. */
  const focused = useRef<Element | null>(null);
  /** Clicks that came too early. Each one starts the wait again. */
  const [tooEarly, setTooEarly] = useState(0);
  const problem = approvals.problems.get(id);
  const sending = approvals.sending.has(id);
  const outdated = approvals.current === undefined;
  useEffect(() => region.current?.focus(), []);
  // Time or a lost right can take a button away that has the focus.
  useLayoutEffect(() => {
    if (!focused.current || focused.current.isConnected) return;
    focused.current = null;
    if (!document.activeElement || document.activeElement === document.body) region.current?.focus();
  });

  const undecided = request !== undefined && isOpen(request, now);
  const [canApprove, canDeny] = [undecided && request.can_approve === true, undecided && request.can_deny === true];
  // After a problem, a click or a key meant for the last decision must not make another one.
  const armed = sending || !problem || problem.renewed;

  function say(): string {
    if (request && request.status !== 'pending') return resultOf(request, t);
    if (sending) return t.approvals.sending;
    if (!request) {
      const answer = approvals.answers.get(id);
      if (answer) return resultOf(answer, t);
      if (problem?.kind === 'vanished') return t.approvals.vanished;
      return outdated ? t.approvals.outdated : t.approvals.gone;
    }
    if (outdated) return t.approvals.outdated;
    if (!undecided) return t.approvals.timeUp;
    if (!canApprove) return canDeny ? t.approvals.denyOnly : t.approvals.noRight;
    if (!problem) return t.approvals.results.pending;
    return problem.kind === 'refused' ? t.approvals.notTaken : t.approvals.stillOpen;
  }
  const state = say();
  // Whatever moves or replaces the buttons locks them for a moment.
  const settling = useSettling([place, canApprove, canDeny, armed, state, tooEarly], true);
  const locked = sending || outdated || settling;
  const press = (event: MouseEvent, action: () => void) => {
    if (locked || isRepeat(event)) setTooEarly((count) => count + 1);
    else action();
  };

  const decision = (approve: boolean, label: string) => (
    <button
      type="button"
      className={approve ? 'button button-primary' : 'button'}
      aria-disabled={locked}
      aria-describedby={approve ? `${scopeId} ${stateId}` : stateId}
      onClick={(event) => press(event, () => approvals.decide(id, approve))}
    >
      {label}
    </button>
  );

  return (
    <section
      ref={region}
      className="request approval"
      aria-label={t.approvals.details(approvals.nameOf(id))}
      tabIndex={-1}
      onFocus={(event) => (focused.current = event.target)}
      onBlur={() => (focused.current = null)}
      // A key that is held down counts once.
      onKeyDown={(event) => event.repeat && (event.key === 'Enter' || event.key === ' ') && event.preventDefault()}
    >
      <h2>{approvals.nameOf(id)}</h2>
      {request && <Facts request={request} now={now} />}
      {request && canApprove && (
        <p id={scopeId} className="approval-state">
          <strong>{t.approvals.question}</strong> {request.origin.startsWith('routine:') ? t.approvals.onceRoutine : t.approvals.once}
        </p>
      )}
      {/* The others have been said in a notice or an error, wherever someone was. */}
      <p id={stateId} className="approval-state" role={approvals.announced.has(id) || problem ? undefined : 'status'}>
        {state}
      </p>
      <div className="actions">
        {canApprove && armed && decision(true, t.approvals.approve)}
        {canDeny && armed && decision(false, t.approvals.deny)}
        {(canApprove || canDeny) && !armed && (
          <button type="button" className="button" aria-disabled={locked} aria-describedby={stateId} onClick={(event) => press(event, () => approvals.renew(id))}>
            {t.approvals.renew}
          </button>
        )}
        <button type="button" className="button" onClick={(event) => !isRepeat(event) && onClose()}>
          {t.approvals.close}
        </button>
      </div>
    </section>
  );
}

const personName = ({ name }: ApprovalPerson, t: Messages) => (name ? visible(name) : t.approvals.removedPerson);

function originText(origin: string, t: Messages): string {
  const kind = origin.split(':')[0];
  return kind === 'voice' || kind === 'phone' || kind === 'routine' ? t.approvals.origins[kind] : t.approvals.origins.other;
}

function Facts({ request, now }: { request: AppApproval; now: number }) {
  const { t, format } = useI18n();
  const { actor, requester, approver, source, targets } = request;
  const minutes = Math.max(1, Math.ceil((request.expires_at - now) / 60));
  const has = (...domains: string[]) => targets.some(({ domain }) => domains.includes(domain));
  return (
    <dl className="approval-facts">
      <Fact name={t.approvals.requester}>{personName(requester, t)}</Fact>
      {actor.id !== requester.id && <Fact name={t.approvals.actor}>{personName(actor, t)}</Fact>}
      <Fact name={t.approvals.origin}>{originText(request.origin, t)}</Fact>
      <Fact name={t.approvals.tool}>
        <span className="approval-exact">{visible(request.tool)}</span> (
        {source === 'pebbo' ? t.approvals.ownTool : t.approvals.integration(visible(source.replace(/^mcp:/, '')))})
      </Fact>
      <Fact name={t.approvals.targets}>
        {targets.length === 0 ? (
          source === 'pebbo' ? t.approvals.noOwnTargets : t.approvals.noTargets
        ) : (
          <ul>
            {targets.map((target, index) => (
              <li key={index}>
                <Target target={target} />
              </li>
            ))}
          </ul>
        )}
        {has('lock') && <p>{t.approvals.lockHint}</p>}
        {has('cover', 'valve') && <p>{t.approvals.openingHint}</p>}
      </Fact>
      <Fact name={t.approvals.arguments}>
        <Arguments request={request} />
      </Fact>
      <Fact name={t.approvals.reason}>{textFor(t.approvals.reasons, request.reason) ?? t.approvals.reasonOther(visible(request.reason))}</Fact>
      <Fact name={t.approvals.approver}>{personName(approver, t)}</Fact>
      {isOpen(request, now) && <Fact name={t.approvals.deadline}>{t.approvals.remaining(format.time(request.expires_at), minutes)}</Fact>}
    </dl>
  );
}

function Fact({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div>
      <dt>{name}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function Target({ target: { name, domain, area, kind } }: { target: ApprovalTarget }) {
  const { t } = useI18n();
  const type = [textFor(t.approvals.domains, domain) ?? visible(domain), ...(kind ? [visible(kind)] : [])].join(', ');
  return (
    <>
      <strong>{visible(name)}</strong> ({type}) · {area ? t.approvals.area(visible(area)) : t.approvals.noArea}
    </>
  );
}

/** What the core sends, and no more: withheld is not the same as empty. */
function Arguments({ request }: { request: AppApproval }) {
  const { t } = useI18n();
  if (request.arguments === null) return t.approvals.hiddenArguments;
  if (request.status !== 'pending' && request.status !== 'executing') return t.approvals.clearedArguments;
  const entries = Object.entries(request.arguments);
  if (entries.length === 0) return t.approvals.noArguments;
  return (
    <>
      <ul>
        {entries.map(([key, value]) => (
          <li key={key} className="approval-exact">
            {visible(key)}: {exact(value)}
          </li>
        ))}
      </ul>
      {isRounded(entries) && <p>{t.approvals.roundedArguments}</p>}
    </>
  );
}
