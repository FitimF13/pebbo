import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useI18n } from '../i18n';
import { rememberFocus } from '../focus';

const NOTICE_MS = 5000;

interface Question {
  text: string;
  /** The word on the confirming button, the same as on the button that asked. */
  action: string;
}

interface ShellValue {
  /** Say that something worked, visibly and to screen readers. */
  announce(text: string): void;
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
  const [notice, setNotice] = useState('');
  const [question, setQuestion] = useState<Question>();
  const dialog = useRef<HTMLDialogElement>(null);
  const [errors, setErrors] = useState<HTMLElement | null>(null);
  // Counted together with the change, so the effect runs once the page has really changed.
  const [settled, setSettled] = useState(0);
  const restores = useRef<(() => void)[]>([]);
  const nameOf = useRef(t.common.listGoesOn);
  const answer = useRef<((confirmed: boolean) => void) | undefined>(undefined);
  /** Back to where the question came from. */
  const goBack = useRef<(() => void) | undefined>(undefined);

  useEffect(() => {
    if (!notice) return;
    const timeout = window.setTimeout(() => setNotice(''), NOTICE_MS);
    return () => window.clearTimeout(timeout);
  }, [notice]);

  useEffect(() => {
    nameOf.current = t.common.listGoesOn;
  }, [t]);

  useEffect(() => {
    for (const restore of restores.current.splice(0)) restore();
  }, [settled]);

  const holdFocus: ShellValue['holdFocus'] = useCallback((options) => {
    const restore = rememberFocus((item) => nameOf.current(item), options);
    return () => {
      restores.current.push(restore);
      setSettled((count) => count + 1);
    };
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
  const value = useMemo(() => ({ announce: setNotice, confirm, holdFocus, errors }), [confirm, holdFocus, errors]);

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
        <p className="notice" role="status" data-visible={notice !== ''}>
          {notice}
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
