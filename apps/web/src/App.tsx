import { useEffect, useRef } from 'react';
import { Announcer } from './Announcer';
import { ControlCenter } from './control/ControlCenter';
import { useDocumentLanguage, useI18n } from './i18n';
import { useMotionAttribute } from './motion';
import { addressOf, useSection } from './route';
import { Stage } from './Stage';
import { SpokenLanguage, useSpokenLanguage } from './spoken';
import { usePebbo } from './voice/usePebbo';

export function App() {
  const pebbo = usePebbo();
  const { t } = useI18n();
  const section = useSection();
  const spoken = useSpokenLanguage(pebbo.status, section !== undefined);
  const controlButton = useRef<HTMLButtonElement>(null);
  const wasOpen = useRef(false);

  useMotionAttribute();
  useDocumentLanguage(section ? `${t.control.sections[section].label} · Pebbo` : t.face.documentTitle);

  // Back from the control centre, the focus returns to the button that opened it.
  useEffect(() => {
    if (wasOpen.current && !section) controlButton.current?.focus();
    wasOpen.current = section !== undefined;
  }, [section]);

  return (
    <SpokenLanguage value={spoken}>
      {section && <ControlCenter section={section} pebbo={pebbo} />}
      {/* Stays mounted, so a conversation goes on while the control centre is open. */}
      <Stage
        pebbo={pebbo}
        hidden={section !== undefined}
        controlButton={controlButton}
        onOpenControl={() => {
          window.location.hash = addressOf('people');
        }}
      />
      <Announcer pebbo={pebbo} />
    </SpokenLanguage>
  );
}
