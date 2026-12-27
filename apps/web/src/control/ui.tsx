import { createContext, useContext, useId, useRef, useState, type FormEvent, type ReactNode } from 'react';
import type { FaceName } from '../face/expressions';
import { Face } from '../face/Face';
import { errorMessage, translateFromCore, useI18n, type ErrorMessage, type Language } from '../i18n';
import type { ErrorKind } from '../i18n/core';
import { Icon } from '../icons';
import { InTray, isRepeat, useShell } from './shell';
import type { Resource } from './useResource';

/**
 * Text the core wrote itself, marked for screen readers unless it is in the language of the page. An
 * empty mark says that nobody knows the language. What people dictated stands between « and » and can
 * be in any language, so no mark covers it.
 */
export function CoreText({ written, children }: { written: Language | undefined; children: string }) {
  const { language } = useI18n();
  if (written === language) return children;
  // From the first « to the last », because dictated words can contain such marks themselves.
  const [, before, dictated, after] = (written && /^([^«]*«)(.*)(».*)$/s.exec(children)) || [];
  return (
    <span lang={written ?? ''}>
      {dictated ? (
        <>
          {before}
          <span lang="">{dictated}</span>
          {after}
        </>
      ) : (
        children
      )}
    </span>
  );
}

/** A status message of the core: translated if it is known, otherwise quoted as it is. Most are always German. */
export function CoreMessage({ text, written = 'de' }: { text: string; written?: Language | undefined }) {
  const { language } = useI18n();
  return translateFromCore(language, text) ?? <CoreText written={written}>{text}</CoreText>;
}

/** Replaces `{name}` in a text with an element, wherever the language puts it. */
export function Fill({ text, values }: { text: string; values: Record<string, ReactNode> }) {
  return text.split(/(\{\w+\})/).map((part, index) => <span key={index}>{/^\{\w+\}$/.test(part) ? values[part.slice(1, -1)] : part}</span>);
}

/** Pebbo's screen with a face, a title and what to do next: for everything that is empty or missing. */
export function FaceNote({ face, title, children, action }: { face: FaceName; title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="face-note">
      <div className="mini-screen">
        <Face face={face} />
      </div>
      <div className="face-note-text">
        <p className="face-note-title">{title}</p>
        {children && <p>{children}</p>}
        {action}
      </div>
    </div>
  );
}

function Loading() {
  const { t } = useI18n();
  return (
    <div className="loading" role="status">
      <div className="mini-screen">
        <Face face="thinking" />
      </div>
      <p>{t.common.loading}</p>
    </div>
  );
}

const ERROR_FACES: Record<ErrorKind, FaceName> = {
  unreachable: 'offline',
  forbidden: 'sulky',
  missing: 'curious',
  generic: 'sad',
};

function ErrorText({ message }: { message: ErrorMessage }) {
  return (
    <>
      {message.text}
      {message.original && (
        <>
          {' '}
          <q lang="de">{message.original}</q>
        </>
      )}
    </>
  );
}

/** Nothing could be loaded at all: says why and offers another try. Several areas can fail together. */
export function Failure({ area, error, onRetry }: { area: string; error: unknown; onRetry(): Promise<void> }) {
  const { language, t } = useI18n();
  const [trying, setTrying] = useState(false);
  const message = errorMessage(language, t, error);

  async function retry() {
    setTrying(true);
    await onRetry();
    setTrying(false);
  }

  return (
    <div role="alert">
      <span className="visually-hidden">{area}: </span>
      <FaceNote
        face={ERROR_FACES[message.kind]}
        title={t.errors.titles[message.kind]}
        action={
          <button
            type="button"
            className="button"
            aria-label={t.common.actionOn(trying ? t.common.working : t.common.retry, area)}
            aria-disabled={trying}
            onClick={() => void retry()}
          >
            {trying ? t.common.working : t.common.retry}
          </button>
        }
      >
        <ErrorText message={message} />
      </FaceNote>
    </div>
  );
}

/** Set below an area that already says its data is outdated, so nobody reads the same twice. */
const StaleContext = createContext(false);

interface PanelProps<T> {
  /** Its name, which tells its errors apart from those of other areas. */
  area: string;
  resource: Resource<T>;
  children(data: T): ReactNode;
}

interface ActionErrorProps {
  /** The number of the one thing it is about, for whoever has to know which error has the focus. */
  about?: number;
  /** What it is about, which tells it apart from the other errors in view. */
  area: string;
  message: ErrorMessage;
  onDismiss(): void;
  children?: ReactNode;
}

/** The error of an action. It stays in view until someone closes it. */
export function ActionError({ about, area, message, onDismiss, children }: ActionErrorProps) {
  const { t } = useI18n();
  return (
    <InTray>
      <div className="message message-danger" role="alert" data-about={about}>
        <Icon name="alert" />
        <p>
          <strong>{area}:</strong> <ErrorText message={message} />
          {children}
        </p>
        <button type="button" className="icon-button" aria-label={t.common.actionOn(t.common.dismiss, area)} onClick={onDismiss}>
          <Icon name="close" />
        </button>
      </div>
    </InTray>
  );
}

/** One area of the control centre with its loading, error and outdated states. */
export function Panel<T>({ area, resource, children }: PanelProps<T>) {
  const { language, t } = useI18n();
  const saidAbove = useContext(StaleContext);
  const { data, loadError, actionError, busy, reload, dismiss } = resource;
  if (data === undefined) return loadError === undefined ? <Loading /> : <Failure area={area} error={loadError} onRetry={reload} />;
  const stale = loadError !== undefined;
  return (
    <div className="panel" aria-busy={busy}>
      {stale && !saidAbove && (
        <p className="message message-notice" role="status">
          <Icon name="alert" />
          <span>
            {errorMessage(language, t, loadError).kind === 'unreachable' ? t.common.silent : t.common.notRefreshed} {t.common.lastKnown}
          </span>
        </p>
      )}
      {actionError !== undefined && (
        <ActionError area={area} message={errorMessage(language, t, actionError)} onDismiss={dismiss} />
      )}
      <StaleContext value={stale || saidAbove}>{children(data)}</StaleContext>
    </div>
  );
}

export type Tone = 'plain' | 'good' | 'notice' | 'bad';

export function Badge({ tone = 'plain', children }: { tone?: Tone; children: ReactNode }) {
  return <span className={`badge badge-${tone}`}>{children}</span>;
}

/** A pebble with the first letter of a name. */
export function Pebble({ name, id }: { name: string; id: number }) {
  return (
    <span className="pebble" data-hue={id % 5} aria-hidden="true">
      {name.trim().charAt(0).toUpperCase()}
    </span>
  );
}

interface EntryProps {
  mark?: ReactNode;
  title: ReactNode;
  badge?: ReactNode;
  children?: ReactNode;
  actions?: ReactNode;
}

/** One entry of a list with its details and actions. */
export function Entry({ mark, title, badge, children, actions }: EntryProps) {
  return (
    <li className="entry">
      {mark}
      <div className="entry-main">
        <p className="entry-title">
          {title} {badge}
        </p>
        {children}
      </div>
      {actions && <div className="actions entry-actions">{actions}</div>}
    </li>
  );
}

interface ActionProps {
  label: string;
  /** What the action is about, for people who hear the button without seeing its row. */
  item: string;
  kind?: 'plain' | 'primary';
  disabled?: boolean;
  expanded?: boolean;
  onClick(): void;
}

export function ActionButton({ label, item, kind = 'plain', disabled = false, expanded, onClick }: ActionProps) {
  const { t } = useI18n();
  return (
    <button
      type="button"
      className={kind === 'primary' ? 'button button-primary' : 'button'}
      aria-label={t.common.actionOn(label, item)}
      aria-expanded={expanded}
      disabled={disabled}
      // One element can stand for opposite actions, such as pausing and resuming.
      onClick={(event) => !isRepeat(event) && onClick()}
    >
      {label}
    </button>
  );
}

interface RemoveProps {
  label: string;
  item: string;
  question: string;
  onRemove(): Promise<boolean>;
}

/** Removes something after a confirmation that names it. */
export function RemoveButton({ label, item, question, onRemove }: RemoveProps) {
  const { t } = useI18n();
  const { confirm } = useShell();
  async function remove() {
    if (await confirm({ text: question, action: label })) await onRemove();
  }
  return (
    <button type="button" className="button button-danger" aria-label={t.common.actionOn(label, item)} onClick={() => void remove()}>
      {label}
    </button>
  );
}

interface SwitchProps {
  label: string;
  item?: string;
  hint?: string;
  checked: boolean;
  disabled?: boolean;
  onChange(checked: boolean): void;
}

export function Switch({ label, item, hint, checked, disabled = false, onChange }: SwitchProps) {
  const { t } = useI18n();
  const hintId = useId();
  return (
    <label className="switch">
      <input
        type="checkbox"
        role="switch"
        checked={checked}
        disabled={disabled}
        aria-label={item ? t.common.actionOn(label, item) : undefined}
        aria-describedby={hint ? hintId : undefined}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span className="switch-track" aria-hidden="true" />
      <span className="switch-label" aria-hidden={item ? true : undefined}>
        {label}
      </span>
      {hint && (
        <span id={hintId} className="switch-hint" aria-hidden="true">
          {hint}
        </span>
      )}
    </label>
  );
}

export function Field({ label, hint, grow = false, children }: { label: string; hint?: string; grow?: boolean; children: ReactNode }) {
  return (
    <label className={grow ? 'field field-grow' : 'field'}>
      <span>
        {label}
        {hint && <span className="field-hint"> ({hint})</span>}
      </span>
      {children}
    </label>
  );
}

interface FormCardProps {
  title: string;
  submit: string;
  ready: boolean;
  /** Returns whether it worked. What was typed stays there when it did not. */
  onSubmit(): Promise<boolean>;
  onDone?(): void;
  note?: ReactNode;
  children: ReactNode;
}

export function FormCard({ title, submit, ready, onSubmit, onDone, note, children }: FormCardProps) {
  const { t } = useI18n();
  const titleId = useId();
  const sending = useRef(false);
  const [busy, setBusy] = useState(false);

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    // A second click must not send the same thing twice.
    if (!ready || sending.current) return;
    sending.current = true;
    setBusy(true);
    const worked = await onSubmit();
    sending.current = false;
    setBusy(false);
    if (!worked) return;
    onDone?.();
    if (form.contains(document.activeElement)) form.querySelector<HTMLElement>('input, select')?.focus();
  }

  return (
    <form className="card" aria-labelledby={titleId} aria-busy={busy} onSubmit={(event) => void send(event)}>
      <h2 id={titleId}>{title}</h2>
      <div className="fields">
        {children}
        <button type="submit" className="button button-primary" disabled={!ready} aria-disabled={busy}>
          {busy ? t.common.working : submit}
        </button>
      </div>
      {note}
    </form>
  );
}
