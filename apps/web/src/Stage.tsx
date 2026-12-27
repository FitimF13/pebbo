import { useContext, useEffect, useRef, type Ref } from 'react';
import { focusIfLost } from './focus';
import { faceOf, modeOf } from './face/expressions';
import { useI18n, type Messages } from './i18n';
import { Icon, Wordmark } from './icons';
import { LanguageSwitch } from './LanguageSwitch';
import { Robot } from './Robot';
import { SpokenLanguage } from './spoken';
import type { Pebbo } from './voice/usePebbo';

interface StageProps {
  pebbo: Pebbo;
  hidden: boolean;
  onOpenControl(): void;
  controlButton: Ref<HTMLButtonElement>;
}

/** What Pebbo is doing right now, in words. */
export function statusOf(pebbo: Pebbo, t: Messages): { title: string; hint: string } {
  const mode = modeOf(pebbo);
  return mode === 'failed' ? t.face.problems[pebbo.problem ?? 'unreachable'] : t.face.modes[mode];
}

/** The face view: Pebbo on its desk, what it is doing, what was said and the controls. */
export function Stage({ pebbo, hidden, onOpenControl, controlButton }: StageProps) {
  const { t } = useI18n();
  // An empty mark says that nobody knows the language. Without one it would be that of the page.
  const spoken = useContext(SpokenLanguage) ?? '';
  const mainButton = useRef<HTMLButtonElement>(null);
  const mode = modeOf(pebbo);
  const face = faceOf(pebbo);
  const status = statusOf(pebbo, t);
  const connected = pebbo.status === 'connected';
  const canStop = connected || mode === 'waking';
  const couldStop = useRef(canStop);

  // The button to stop is gone, also when the conversation broke off. The other one starts it again.
  useEffect(() => {
    if (couldStop.current && !canStop && !hidden) focusIfLost(mainButton.current);
    couldStop.current = canStop;
  }, [canStop, hidden]);

  return (
    <main className="stage" data-mode={mode} hidden={hidden}>
      <header className="stage-bar">
        <h1>
          <Wordmark label="Pebbo" />
        </h1>
        <div className="stage-tools">
          <LanguageSwitch />
          <button ref={controlButton} type="button" className="button" onClick={onOpenControl}>
            <Icon name="settings" />
            {t.face.openControl}
          </button>
        </div>
      </header>

      <div className="stage-pebbo">
        <Robot
          mode={mode}
          face={face}
          level={pebbo.level}
          mouthLevel={pebbo.mouthLevel}
          speaking={pebbo.state.botSpeaking}
          label={t.face.image(t.face.expressions[face])}
        />
      </div>

      <div className="console">
        <div>
          <p className="status-title">{status.title}</p>
          <p className="status-hint">{status.hint}</p>
        </div>

        {connected && (pebbo.heard || pebbo.says) && (
          // Pebbo hears and speaks its own language, whatever the interface speaks.
          <section className="captions" aria-label={t.face.captions}>
            {pebbo.heard && (
              <p className="caption-user">
                <span className="caption-name">{t.face.youSaid}:</span> <span lang={spoken}>{pebbo.heard}</span>
              </p>
            )}
            {pebbo.says && (
              <p className="caption-pebbo">
                <span className="caption-name">{t.face.pebboSaid}:</span> <span lang={spoken}>{pebbo.says}</span>
              </p>
            )}
          </section>
        )}

        <div className="stage-controls" role="group" aria-label={t.face.controls}>
          {/* One element for waking and muting, so the keyboard focus survives the change. */}
          <button
            ref={mainButton}
            type="button"
            className={connected ? 'button' : 'button button-primary button-wake'}
            {...(connected ? { 'aria-pressed': pebbo.muted } : { 'aria-disabled': mode === 'waking' })}
            onClick={() => {
              if (connected) pebbo.toggleMute();
              else if (mode !== 'waking') void pebbo.start();
            }}
          >
            <Icon name={!connected ? 'sun' : pebbo.muted ? 'mic-off' : 'mic'} />
            {connected ? t.face.mute : mode === 'waking' ? t.face.waking : mode === 'failed' ? t.face.retry : t.face.wake}
          </button>
          {canStop && (
            <button type="button" className="button" onClick={pebbo.stop}>
              <Icon name={connected ? 'moon' : 'close'} />
              {connected ? t.face.sleep : t.common.cancel}
            </button>
          )}
        </div>
      </div>
    </main>
  );
}
