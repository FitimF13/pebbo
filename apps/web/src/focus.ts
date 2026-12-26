/** Keeps the keyboard focus close to where someone was working when what they used disappears. */
import { useLayoutEffect, useRef, type FocusEvent } from 'react';

export const SECTION_TITLE_ID = 'section-title';

/** Puts the focus on the title of the section, where reading starts. */
export function focusSectionTitle(): void {
  document.getElementById(SECTION_TITLE_ID)?.focus();
}

/** Focuses something that took the place of what had the focus before. Never steals it. */
export function focusIfLost(element: HTMLElement | null): void {
  if (isLost()) element?.focus();
}

/** Also lost: a button of a dialog that has just closed keeps the focus for a moment. */
function isLost(): boolean {
  const active = document.activeElement;
  return !active || active === document.body || active.closest('dialog:not([open])') !== null;
}

/**
 * For controls that go by themselves, such as when a time runs out. Give the result to an element
 * around them, or to the control itself. `move` puts the focus elsewhere once the control that had
 * it is gone, and only then: whoever has left it before is not moved.
 */
export function useFocusOfGone(move: () => void) {
  const focused = useRef<Element | null>(null);
  // React reports no blur when it removes the control.
  useLayoutEffect(() => {
    if (!focused.current || focused.current.isConnected) return;
    focused.current = null;
    if (isLost()) move();
  });
  return {
    onFocus: (event: FocusEvent) => {
      focused.current = event.target;
    },
    onBlur: (event: FocusEvent) => {
      // Going to another window is a blur as well, but the control keeps the focus of the page.
      if (document.activeElement !== event.target) focused.current = null;
    },
  };
}

/**
 * Safari gives a button, a checkbox or a choice no focus when it is clicked, while other browsers do. What
 * follows a click relies on it: Escape closes the menu from there, and a dialog gives the focus back there.
 * A button that is "clicked" by Enter in a field of its form has no `detail`, and the focus stays in the field.
 */
export function focusClickedControls(): void {
  const onClick = (event: MouseEvent) => {
    if (event.detail === 0 || !(event.target instanceof Element)) return;
    const clicked = event.target.closest('button, input, label');
    const control = clicked instanceof HTMLLabelElement ? clicked.control : clicked;
    if (!(control instanceof HTMLElement) || !control.matches('button, [type=checkbox], [type=radio]')) return;
    if (control !== document.activeElement) control.focus({ preventScroll: true });
  };
  // On the way down, so the focus is there before anything handles the click.
  window.addEventListener('click', onClick, true);
}

/** Puts the focus on an entry or an area, which are not controls and only take it this way. */
function focusPlace(place: HTMLElement, nameOf: (item: string) => string): void {
  if (!place.hasAttribute('tabindex')) place.tabIndex = -1;
  const title = place.matches('.entry') && place.querySelector('.entry-title')?.textContent?.trim();
  if (title) {
    // Otherwise a screen reader reads the whole entry with all its buttons, and its name first.
    place.setAttribute('aria-label', nameOf(title));
    place.addEventListener('blur', () => place.removeAttribute('aria-label'), { once: true });
  }
  place.focus();
}

/** Everything beside an entry, the closest first: what follows it, then what comes before it. */
function neighbours(entry: Element | null): Element[] {
  const all = [...(entry?.parentElement?.children ?? [])];
  const index = entry ? all.indexOf(entry) : 0;
  return [...all.slice(index + 1), ...all.slice(0, index).reverse()];
}

/**
 * Remembers where someone is working before a change: at `from`, or where the focus is. The returned
 * function gives the focus back after the page has changed, if it got lost: to the same control, its
 * entry, a neighbour, the surrounding area or the title. It never takes the focus away from
 * something else. With `onlyIfGone` it leaves everything as it is while the control is still on the
 * page. `nameOf` words an entry for screen readers.
 */
export function rememberFocus(
  nameOf: (item: string) => string,
  { from = document.activeElement, onlyIfGone = false }: { from?: Element | null | undefined; onlyIfGone?: boolean } = {},
): () => void {
  if (!(from instanceof HTMLElement) || from === document.body) return () => undefined;
  const entry = from.closest('.entry, .request');
  const places = [entry, ...neighbours(entry), from.closest('form'), from.closest('section')];
  return () => {
    if (onlyIfGone && from.isConnected) return;
    if (isLost() && from.isConnected && from !== entry) from.focus();
    for (const place of places) {
      if (!isLost()) return;
      if (place instanceof HTMLElement && place.isConnected) focusPlace(place, nameOf);
    }
    if (isLost()) focusSectionTitle();
  };
}
