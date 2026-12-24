import { modeOf } from './face/expressions';
import { useI18n } from './i18n';
import { statusOf } from './Stage';
import type { Pebbo } from './voice/usePebbo';

/**
 * Tells screen readers what lasts: asleep, waking, connected, muted and failures. A screen reader on
 * loudspeakers is heard by the open microphone, so once it is on, nothing here changes with the
 * conversation and nothing contains Pebbo's name, which would wake it.
 */
export function Announcer({ pebbo }: { pebbo: Pebbo }) {
  const { t } = useI18n();
  const mode = modeOf(pebbo);
  const { title, hint } = statusOf(pebbo, t);
  const { waking, connected, muted } = t.face.announce;
  const calm = mode === 'asleep' ? `${title}. ${hint}` : mode === 'waking' ? waking : mode === 'muted' ? muted : connected;

  // Both stay on the page, because screen readers miss text in a region that is only just added.
  return (
    <div className="visually-hidden">
      <p role="status">{mode === 'failed' ? '' : calm}</p>
      <p role="alert">{mode === 'failed' ? `${title}. ${hint}` : ''}</p>
    </div>
  );
}
