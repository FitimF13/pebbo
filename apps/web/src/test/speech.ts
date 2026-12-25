import { onTestFinished } from 'vitest';

/** What screen readers add to a title, to an area and to a button. */
export const SPOKEN = {
  de: { title: 'Überschrift Ebene 1', area: 'Region', button: 'Schaltfläche' },
  en: { title: 'heading level 1', area: 'region', button: 'button' },
};

/**
 * Notes in order what the page gives a screen reader to say by itself: what gets the focus, the
 * question of a dialog and what appears in messages: all of the message, or only what is new in it
 * with `aria-atomic="false"`. A rough model. A real screen reader may leave
 * something out, add something or say it in another order.
 */
export function listen(language: keyof typeof SPOKEN): string[] {
  const said: string[] = [];
  const say = (text: string | null | undefined) => text?.trim() && said.push(text.trim());

  const focused = ({ target }: FocusEvent) => {
    if (!(target instanceof HTMLElement)) return;
    const name = target.getAttribute('aria-label') ?? target.textContent;
    const value = target instanceof HTMLInputElement ? target.value : '';
    const question = target.closest('dialog')?.querySelector('.dialog-question');
    if (question) {
      // The dialog opens a moment before its question is written.
      const place = said.push('') - 1;
      queueMicrotask(() => (said[place] = question.textContent.trim()));
    }
    say([name, target.matches('button') && SPOKEN[language].button, value].filter(Boolean).join(', '));
  };
  document.addEventListener('focusin', focused);

  const messages = '[role="status"], [role="alert"]';
  const changes = new MutationObserver((records) => {
    const changed = new Set<Element>();
    for (const { target, addedNodes } of records) {
      const around = (target instanceof Element ? target : target.parentElement)?.closest(messages);
      if (around?.getAttribute('aria-atomic') === 'false') {
        for (const node of addedNodes) if (node.isConnected) say(node.textContent);
        if (target instanceof Text) say(target.data);
        continue;
      }
      if (around) changed.add(around);
      for (const node of addedNodes) {
        if (!(node instanceof Element)) continue;
        for (const message of [node, ...node.querySelectorAll('*')]) if (message.matches(messages)) changed.add(message);
      }
    }
    for (const message of changed) if (message.isConnected) say(message.textContent);
  });
  changes.observe(document.body, { subtree: true, childList: true, characterData: true });

  onTestFinished(() => {
    document.removeEventListener('focusin', focused);
    changes.disconnect();
  });
  return said;
}

/** From every point on, all of it together. The core joins short transcripts that follow each other. */
export const joined = (said: string[]) => said.map((_, index) => said.slice(index).join(' '));
