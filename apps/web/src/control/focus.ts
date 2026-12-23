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

const isLost = () => !document.activeElement || document.activeElement === document.body;

/**
 * Remembers the focus before a change. The returned function gives it back after the page has
 * changed, if it got lost: to the same control, its entry, a neighbour, the surrounding area or
 * the title. It never takes the focus away from something else.
 */
export function rememberFocus(): () => void {
  const active = document.activeElement;
  if (!(active instanceof HTMLElement) || active === document.body) return () => undefined;
  const entry = active.closest('.entry, .request');
  const places = [
    active,
    entry,
    entry?.nextElementSibling,
    entry?.previousElementSibling,
    active.closest('form'),
    active.closest('section'),
  ];
  return () => {
    for (const place of places) {
      if (!isLost()) return;
      if (!(place instanceof HTMLElement) || !place.isConnected) continue;
      // Entries and areas are not controls. They only take the focus when it is put there.
      if (place !== active && !place.hasAttribute('tabindex')) place.tabIndex = -1;
      place.focus();
    }
    if (isLost()) focusSectionTitle();
  };
}
