import { useSyncExternalStore } from 'react';

/** The areas of the control centre in the order of the navigation. */
export const SECTION_GROUPS = {
  household: ['people', 'memories', 'reminders'],
  everyday: ['approvals', 'routines', 'calendar'],
  connections: ['devices', 'integrations', 'compute', 'instances'],
} as const;

export type SectionGroup = keyof typeof SECTION_GROUPS;
export type Section = (typeof SECTION_GROUPS)[SectionGroup][number];

const SECTIONS: readonly string[] = Object.values(SECTION_GROUPS).flat();

/** The address of the face view. */
export const HOME = '#/';

export const addressOf = (section: Section): string => `#/control/${section}`;

/** The open section, or nothing for the face view. `#/kontrollzentrum` is the address of older guides. */
export function sectionOf(hash: string): Section | undefined {
  const match = /^#\/(?:control|kontrollzentrum)(?:\/([a-z]*))?$/.exec(hash);
  if (!match) return undefined;
  return SECTIONS.includes(match[1] ?? '') ? (match[1] as Section) : 'people';
}

function subscribe(listener: () => void): () => void {
  window.addEventListener('hashchange', listener);
  return () => window.removeEventListener('hashchange', listener);
}

export function useSection(): Section | undefined {
  return sectionOf(useSyncExternalStore(subscribe, () => window.location.hash));
}
