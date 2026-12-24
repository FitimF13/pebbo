import type { Approval, ApprovalPerson, ApprovalTarget } from '@pebbo/contracts';
import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { useI18n, type Messages } from '../i18n';
import { addressOf } from '../route';
import { exact, stateOf, visible, type ShownState } from './approvalState';
import { isOpen } from './approvalsApi';
import { useSettling } from './decisions';
import { isRepeat, useShell } from './shell';
import { ActionButton, Badge, Entry, FaceNote, Panel, type Tone } from './ui';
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
  const newest = waiting.reduce<Approval | undefined>((last, next) => (last && last.created_at >= next.created_at ? last : next), undefined);
  const unknown = resource.loadError !== undefined && !silent && !here;
  const text = waiting.length > 0 ? t.approvals.waiting(waiting.length) : unknown ? t.approvals.waitingUnknown : '';
  return (
    <div className={text && !here ? 'request approval-notice' : 'visually-hidden'}>
      {/* It stays on the page, because screen readers miss a region that is only just added. */}
      <p role="status">
        {/* A new element for a new request, so it is read out also when the number stays the same. */}
        <span key={newest?.id ?? 0}>{text}</span>
      </p>
      {text && !here && (
        <a className="button" href={addressOf('approvals')}>
          {t.routines.toApprovals}
        </a>
      )}
    </div>
  );
}

/** Requests for an approval: which ones wait, one of them in detail with yes and no, and what became of the others. */
export function Approvals({ approvals }: { approvals: ApprovalsState }) {
  const { t } = useI18n();
  return (
    <Panel area={t.control.sections.approvals.label} resource={approvals.resource}>
      {(requests) => <Requests requests={requests} approvals={approvals} />}
    </Panel>
  );
}

function Requests({ requests, approvals }: { requests: Approval[]; approvals: ApprovalsState }) {
  const { t, format } = useI18n();
  const { holdFocus } = useShell();
  const [chosen, setChosen] = useState<number>();
  const opener = useRef<Element | null>(null);
  // What expires first comes first, so a new request never moves the others.
  const open = requests
    .filter(({ status }) => status === 'pending' || status === 'executing')
    .sort((a, b) => a.expires_at - b.expires_at || a.id - b.id);
  const closed = requests.filter((request) => !open.includes(request));
  const settling = useSettling([chosen ?? 0, ...open.map(({ id }) => id)]);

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
                meta={`${t.approvals.asked(format.time(request.created_at))} · ${t.approvals.until(format.time(request.expires_at))}`}
                actions={
                  <ActionButton
                    label={t.approvals.look}
                    item={t.approvals.item(visible(request.tool), format.timeExact(request.created_at))}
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
          settling={settling}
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
                meta={t.approvals.closedAt(format.dateTime(request.decided_at ?? request.created_at))}
                result={t.approvals.results[stateOf(request)]}
              />
            ))}
          </ul>
        </section>
      )}
      <p className="hint">{t.approvals.hint}</p>
    </>
  );
}

/** One request in a list. People, devices and arguments are only in the details. */
function Row({ request, meta, result, actions }: { request: Approval; meta: string; result?: string; actions?: ReactNode }) {
  const { t } = useI18n();
  const state = stateOf(request);
  return (
    <Entry title={visible(request.tool)} badge={<Badge tone={TONES[state]}>{t.approvals.states[state]}</Badge>} actions={actions}>
      <p className="entry-meta">{meta}</p>
      {result && <p className="entry-meta">{result}</p>}
    </Entry>
  );
}

interface DetailsProps {
  id: number;
  /** Missing once the core no longer has it. */
  request: Approval | undefined;
  approvals: ApprovalsState;
  /** The page has just changed, so a click may have been meant for something else. */
  settling: boolean;
  onClose(): void;
}

/** Everything the core says about one request, and the decision if it can be made now. */
function Details({ id, request, approvals, settling, onClose }: DetailsProps) {
  const { t } = useI18n();
  const now = useNow();
  const stateId = useId();
  const region = useRef<HTMLElement>(null);
  const sending = approvals.sending.has(id);
  const outdated = approvals.current === undefined;
  useEffect(() => region.current?.focus(), []);

  const undecided = request !== undefined && isOpen(request, now);
  const [canApprove, canDeny] = [undecided && request.can_approve === true, undecided && request.can_deny === true];
  const locked = sending || outdated || settling;

  function say(): string {
    if (!request) return outdated ? t.approvals.outdated : t.approvals.gone;
    if (request.status !== 'pending') return t.approvals.results[stateOf(request)];
    if (sending) return t.approvals.sending;
    if (outdated) return t.approvals.outdated;
    if (!undecided) return t.approvals.timeUp;
    if (!canApprove) return canDeny ? t.approvals.denyOnly : t.approvals.noRight;
    return approvals.unclear.has(id) ? t.approvals.stillOpen : t.approvals.once;
  }

  const decision = (approve: boolean, label: string) => (
    <button
      type="button"
      className={approve ? 'button button-primary' : 'button'}
      aria-disabled={locked}
      aria-describedby={stateId}
      onClick={(event) => !isRepeat(event) && !locked && approvals.decide(id, approve)}
    >
      {label}
    </button>
  );

  return (
    <section ref={region} className="request approval" aria-label={t.approvals.details} tabIndex={-1}>
      {canApprove && <h2>{t.approvals.question}</h2>}
      {request && <Facts request={request} now={now} />}
      {/* What was decided here has been said in a notice or an error. */}
      <p id={stateId} className="approval-state" role={approvals.decidedHere.has(id) || approvals.unclear.has(id) ? undefined : 'status'}>
        {say()}
      </p>
      <div className="actions">
        {canApprove && decision(true, t.approvals.approve)}
        {canDeny && decision(false, t.approvals.deny)}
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

function Facts({ request, now }: { request: Approval; now: number }) {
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
          t.approvals.noTargets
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
      <Fact name={t.approvals.reason}>{t.approvals.reasons[request.reason] ?? t.approvals.reasonOther(visible(request.reason))}</Fact>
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
  const type = [t.approvals.domains[domain] ?? visible(domain), ...(kind ? [visible(kind)] : [])].join(', ');
  return (
    <>
      <strong>{visible(name)}</strong> ({type}) · {area ? t.approvals.area(visible(area)) : t.approvals.noArea}
    </>
  );
}

/** What the core sends, and no more: withheld is not the same as empty. */
function Arguments({ request }: { request: Approval }) {
  const { t } = useI18n();
  if (request.arguments === null) return t.approvals.hiddenArguments;
  if (request.status !== 'pending' && request.status !== 'executing') return t.approvals.clearedArguments;
  const entries = Object.entries(request.arguments);
  if (entries.length === 0) return t.approvals.noArguments;
  return (
    <ul>
      {entries.map(([key, value]) => (
        <li key={key} className="approval-exact">
          {visible(key)}: {exact(value)}
        </li>
      ))}
    </ul>
  );
}
