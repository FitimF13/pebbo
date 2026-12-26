import { useState, useSyncExternalStore } from 'react';
import { Alert } from 'react-native';
import type { RelayAccess } from '@pebbo/contracts';
import { NativeButton } from '../components/NativeButton';
import { Card, Muted, Notice, Row, SectionTitle } from '../components/ui';
import type { ErrorCode } from '../errors';
import { useLatestStrings, useStrings } from '../i18n';
import type { Away } from '../relay/away';
import { useReport, useSession } from '../session';
import { useTheme } from '../theme';

/** Using the app away from home: off until the person agrees to the address of the relay (decision 171). */
export function AwaySection({ away }: { away: Away }) {
  const theme = useTheme();
  const strings = useStrings();
  const latest = useLatestStrings();
  const report = useReport();
  const { active, announce } = useSession();
  const { possible, address, moved, place, problem } = useSyncExternalStore(away.subscribe, () => away.state);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<ErrorCode | 'none'>();
  const texts = strings.settings.relay;

  async function change(work: () => Promise<void>) {
    setBusy(true);
    setNote(undefined);
    try {
      await work();
    } catch (cause) {
      setNote(report(cause));
    } finally {
      setBusy(false);
    }
  }

  const agree = (relay: RelayAccess) =>
    change(async () => {
      // The question can still be open when the phone shows another Pebbo.
      if (!active()) return;
      await away.agree(relay);
      announce(latest.current.settings.relay.isOn);
    });

  const ask = () =>
    change(async () => {
      const relay = await away.offer();
      if (!active()) return;
      if (!relay) {
        setNote('none');
        announce(latest.current.settings.relay.none);
        return;
      }
      const { settings, common } = latest.current;
      Alert.alert(settings.relay.agreeTitle, settings.relay.agreeText(relay.address), [
        { text: common.cancel, style: 'cancel' },
        { text: settings.relay.agree, onPress: () => void agree(relay) },
      ]);
    });

  const forget = () =>
    change(async () => {
      await away.forget();
      announce(latest.current.settings.relay.isOff);
    });

  const said = note === 'none' ? texts.none : note && strings.errors[note];
  return (
    <>
      <SectionTitle>{texts.title}</SectionTitle>
      <Card>
        {address === undefined ? (
          <>
            <Muted>{possible ? texts.hint : texts.needsCode}</Muted>
            {said && <Notice>{said}</Notice>}
            {possible && (
              <NativeButton kind="quiet" wide label={busy ? texts.asking : texts.on} disabled={busy} onPress={() => void ask()} />
            )}
          </>
        ) : (
          <>
            <Row label={texts.address} value={address} />
            <Row
              label={texts.state}
              value={place ? texts[place] : texts.nowhere}
              dot={place ? theme.success : theme.muted}
            />
            {problem && <Notice>{strings.errors[problem]}</Notice>}
            {moved && <Notice>{texts.moved(moved.address)}</Notice>}
            {said && <Notice>{said}</Notice>}
            {moved && <NativeButton wide label={texts.agreeMoved} disabled={busy} onPress={() => void agree(moved)} />}
            <NativeButton kind="quiet" wide label={texts.off} disabled={busy} onPress={() => void forget()} />
          </>
        )}
      </Card>
    </>
  );
}
