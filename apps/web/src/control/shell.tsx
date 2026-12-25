import { createContext, Fragment, useCallback, useContext, useEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useI18n } from '../i18n';
import { rememberFocus } from '../focus';

const NOTICE_MS = 5000;

interface Notice {
  key: number;
  text: string;
  about: number | undefined;
  until: number;
}

interface Question {
  text: string;
  /** The word on the confirming button, the same as on the button that asked. */
  action: string;
}

interface ShellValue {
  /**
   * Say that something worked, visibly and to screen readers. It takes the place of the notice
   * before it. A notice `about` something, such as one request, only takes the place of the one
   * about the same: the results of two requests stay in view together, each for its own time.
   */
  announce(text: string, about?: number): void;
  /** Ask before something is gone for good. */
  confirm(question: Question): Promise<boolean>;
  /**
   * Call before something may disappear, and call the result after the change. If the keyboard
   * focus got lost with it, it moves to the closest thing that is still there: close to `from`, or
   * to where the focus was. `onlyIfGone` is for changes nobody asked for: they move the focus only
   * when the control that had it is no longer on the page.
   */
  holdFocus(options?: { from?: Element | undefined; onlyIfGone?: boolean }): () => void;
  /** Where errors of actions stay in view, one below the other. */
  errors: HTMLElement | null;
}

const ShellContext = createContext<ShellValue | undefined>(undefined);

export function useShell(): ShellValue {
  const shell = useContext(ShellContext);
  if (!shell) throw new Error('Control centre panels need a <Shell> around them.');
  return shell;
}

/** The second click of a double click. It was meant for what stood here before. */
export const isRepeat = (event: MouseEvent) => event.detail > 1;

/** Notices and the confirmation dialog that all panels share. */
export function Shell({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  const [notices, setNotices] = useState<Notice[]>([]);
  const lastNotice = useRef(0);
  const [question, setQuestion] = useState<Question>();
  const dialog = useRef<HTMLDialogElement>(null);
  const [errors, setErrors] = useState<HTMLElement | null>(null);
  // Kept in the state with the change, so each one runs once its own change is on the page. An
  // effect can call `holdFocus` just before the one below runs for an earlier change.
  const [restores, setRestores] = useState<(() => void)[]>([]);
  const nameOf = useRef(t.common.listGoesOn);
  const answer = useRef<((confirmed: boolean) => void) | undefined>(undefined);
  /** Back to where the question came from. */
  const goBack = useRef<(() => void) | undefined>(undefined);

  useEffect(() => {
    if (notices.length === 0) return;
    const next = Math.min(...notices.map(({ until }) => until));
    const timeout = window.setTimeout(() => setNotices((now) => now.filter(({ until }) => until > next)), Math.max(0, next - Date.now()));
    return () => window.clearTimeout(timeout);
  }, [notices]);

  const announce: ShellValue['announce'] = useCallback((text, about) => {
    const notice = { key: ++lastNotice.current, text, about, until: Date.now() + NOTICE_MS };
    setNotices((now) => [...now.filter((other) => other.about !== about), ...(text ? [notice] : [])]);
  }, []);

  useEffect(() => {
    nameOf.current = t.common.listGoesOn;
  }, [t]);

  useEffect(() => {
    if (restores.length === 0) return;
    for (const restore of restores) restore();
    setRestores((now) => now.filter((restore) => !restores.includes(restore)));
  }, [restores]);

  const holdFocus: ShellValue['holdFocus'] = useCallback((options) => {
    const restore = rememberFocus((item) => nameOf.current(item), options);
    return () => setRestores((now) => [...now, restore]);
  }, []);

  const confirm = useCallback(
    (next: Question) =>
      new Promise<boolean>((resolve) => {
        answer.current?.(false);
        answer.current = resolve;
        setQuestion(next);
        // A refresh can remove the entry while the question about it is open.
        if (!dialog.current?.open) goBack.current = rememberFocus((item) => nameOf.current(item));
        // A modal dialog keeps the focus inside, closes with Escape and gives the focus back if it can.
        dialog.current?.showModal();
      }),
    [],
  );
  const value = useMemo(() => ({ announce, confirm, holdFocus, errors }), [announce, confirm, holdFocus, errors]);

  const settle = (confirmed: boolean) => {
    answer.current?.(confirmed);
    answer.current = undefined;
    if (dialog.current?.open) dialog.current.close();
    // Does nothing if the browser gave the focus back or someone has already moved on.
    goBack.current?.();
    goBack.current = undefined;
  };

  return (
    <ShellContext value={value}>
      {children}
      <dialog ref={dialog} className="dialog" role="alertdialog" aria-labelledby="dialog-question" onClose={() => settle(false)}>
        <p id="dialog-question" className="dialog-question">
          {question?.text}
        </p>
        <div className="actions">
          <button type="button" className="button" autoFocus onClick={() => settle(false)}>
            {t.common.cancel}
          </button>
          <button type="button" className="button button-danger-solid" onClick={(event) => !isRepeat(event) && settle(true)}>
            {question?.action}
          </button>
        </div>
      </dialog>
      {/* What has to be seen shares one place, so nothing covers anything else. */}
      <div className="tray">
        {/* Not atomic: what is new is read out, without what still stands beside it. */}
        <p className="notice" role="status" aria-atomic="false" data-visible={notices.length > 0}>
          {notices.map(({ key, text }, index) => (
            <Fragment key={key}>
              {index > 0 && <br />}
              {text}
            </Fragment>
          ))}
        </p>
        <div className="tray-errors" ref={setErrors} />
      </div>
    </ShellContext>
  );
}

/** Keeps an error in view, together with those of other areas. */
export function InTray({ children }: { children: ReactNode }) {
  const { errors } = useShell();
  useEffect(() => {
    // The newest comes last. With large text, several may need more room than there is.
    if (errors?.lastElementChild instanceof HTMLElement) errors.scrollTop = errors.lastElementChild.offsetTop - errors.offsetTop;
  }, [errors]);
  return errors && createPortal(children, errors);
}
