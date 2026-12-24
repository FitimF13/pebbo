/** Keeps the keyboard focus close to where someone was working when what they used disappears. */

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
