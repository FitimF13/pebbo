import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from 'react';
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
   * to where the focus was.
   */
  holdFocus(from?: Element): () => void;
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
  // Set together with the change, so its effect runs once the page has really changed.
  const [lostFocus, setLostFocus] = useState<{ restore(): void }>();
  const answer = useRef<((confirmed: boolean) => void) | undefined>(undefined);

  useEffect(() => {
    if (!notice) return;
    const timeout = window.setTimeout(() => setNotice(''), NOTICE_MS);
    return () => window.clearTimeout(timeout);
  }, [notice]);

  useEffect(() => lostFocus?.restore(), [lostFocus]);

  const holdFocus = useCallback(
    (from?: Element) => {
      const restore = rememberFocus(t.common.listGoesOn, from);
      return () => setLostFocus({ restore });
    },
    [t],
  );

  const confirm = useCallback(
    (next: Question) =>
      new Promise<boolean>((resolve) => {
        answer.current?.(false);
        answer.current = resolve;
        setQuestion(next);
        // A modal dialog keeps the focus inside, closes with Escape and gives the focus back.
        dialog.current?.showModal();
      }),
    [],
  );
  const value = useMemo(() => ({ announce: setNotice, confirm, holdFocus }), [confirm, holdFocus]);

  const settle = (confirmed: boolean) => {
    answer.current?.(confirmed);
    answer.current = undefined;
    if (dialog.current?.open) dialog.current.close();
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
      <p className="notice" role="status" data-visible={notice !== ''}>
        {notice}
      </p>
    </ShellContext>
  );
}
