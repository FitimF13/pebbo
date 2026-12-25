import type { ReactNode } from 'react';

/** Line icons on a 24 by 24 grid. They always stand next to a text or a label. */
const ICONS = {
  settings: <><path d="M4 7h9M19 7h1M4 17h1M11 17h9" /><circle cx="16" cy="7" r="2.6" /><circle cx="8" cy="17" r="2.6" /></>,
  mic: <><rect x="9" y="3" width="6" height="11" rx="3" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" /></>,
  'mic-off': <><path d="M15 10V6a3 3 0 0 0-5.7-1.3M9 9v2a3 3 0 0 0 4.8 2.4M5 11a7 7 0 0 0 11 5.7M19 11a7 7 0 0 1-.6 2.8M12 18v3M4 3.5l16 17" /></>,
  moon: <path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5Z" />,
  sun: <><circle cx="12" cy="12" r="4" /><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M18.7 5.3l-1.4 1.4M6.7 17.3l-1.4 1.4" /></>,
  back: <path d="M19 12H5M11 6l-6 6 6 6" />,
  close: <path d="M6 6l12 12M18 6 6 18" />,
  chevron: <path d="M6 9.5l6 6 6-6" />,
  check: <path d="M5 12.5l4.5 4.5L19 7.5" />,
  alert: <><path d="M12 8v5M12 16.5v.1" /><circle cx="12" cy="12" r="9" /></>,
  people: <><circle cx="9" cy="8.5" r="3.5" /><path d="M2.5 19.5c.6-3.5 3.2-5.5 6.5-5.5s5.9 2 6.5 5.5M16 5.3a3.5 3.5 0 0 1 0 6.4M18 14.5c2 .8 3.2 2.5 3.5 5" /></>,
  memories: <path d="M12 20.5S3.5 15.7 3.5 9.7A4.7 4.7 0 0 1 12 7a4.7 4.7 0 0 1 8.5 2.7c0 6-8.5 10.8-8.5 10.8Z" />,
  reminders: <><path d="M6 10a6 6 0 0 1 12 0c0 5 2 6.5 2 6.5H4S6 15 6 10Z" /><path d="M10 20a2.2 2.2 0 0 0 4 0" /></>,
  approvals: <><path d="M12 2.8l7.5 2.7v5.6c0 4.8-3 8.3-7.5 10.1-4.5-1.8-7.5-5.3-7.5-10.1V5.5Z" /><path d="M8.5 12l2.5 2.5 4.5-5" /></>,
  routines: <><path d="M4 12a8 8 0 0 1 13.7-5.6L20 8.5M20 4v4.5h-4.5M20 12a8 8 0 0 1-13.7 5.6L4 15.5M4 20v-4.5h4.5" /></>,
  calendar: <><rect x="3.5" y="5" width="17" height="15.5" rx="3.5" /><path d="M3.5 10h17M8 2.8V6.5M16 2.8V6.5" /></>,
  devices: <><rect x="7" y="2.5" width="10" height="19" rx="2.8" /><path d="M11 18.5h2" /></>,
  integrations: <><path d="M9 3v5M15 3v5M6.5 8h11v3.5a5.5 5.5 0 0 1-11 0ZM12 17v4" /></>,
  compute: <><rect x="6" y="6" width="12" height="12" rx="2.5" /><path d="M10 2.5V6M14 2.5V6M10 18v3.5M14 18v3.5M2.5 10H6M2.5 14H6M18 10h3.5M18 14h3.5" /></>,
  instances: <><path d="M3 11l6-5 6 5v8.5H3ZM15 9.5h6v10h-6" /><path d="M7.5 19.5V15h3v4.5" /></>,
} satisfies Record<string, ReactNode>;

export type IconName = keyof typeof ICONS;

export function Icon({ name }: { name: IconName }) {
  return (
    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">
      {ICONS[name]}
    </svg>
  );
}

/** The word "Pebbo" with the three sparks from the concept art. */
export function Wordmark({ label }: { label?: string }) {
  return (
    <svg className="wordmark" viewBox="0 0 178 60" {...(label ? { role: 'img', 'aria-label': label } : { 'aria-hidden': true })}>
      <path d="M8 52V15h13a11.5 11.5 0 0 1 0 23H8" />
      <path d="M44 41h20a10.5 11 0 1 0-3 8" />
      <path d="M76 12v29" />
      <circle cx="86.5" cy="41.5" r="10.5" />
      <path d="M108 12v29" />
      <circle cx="118.5" cy="41.5" r="10.5" />
      <circle cx="145" cy="41.5" r="10.5" />
      <path className="wordmark-sparks" d="M148 21l-1.5-10M158 25l6.5-8.5M164 34l9-3" />
    </svg>
  );
}
