/**
 * The person's own voice (docs/voices.md): what Pebbo may do with it, agreeing, pausing, taking it back.
 * Every state shown is the core's own answer, and the core decides whether a change is allowed.
 */
import { useCallback, useState } from 'react';
import { Alert } from 'react-native';
import { useFocusEffect } from '@react-navigation/native';
import { VOICE_TERMS, type VoiceView } from '@pebbo/contracts';
import { NativeButton } from '../components/NativeButton';
import { AppText, Card, Loading, Muted, Notice, SectionTitle } from '../components/ui';
import type { ErrorCode } from '../errors';
import { useLatestStrings, useLocalisation } from '../i18n';
import type { voiceDe } from '../i18n/voice';
import { onReturn, useNewestAnswer } from '../polling';
import { useReport, useSession } from '../session';
import { useTheme } from '../theme';

type Change = keyof (typeof voiceDe)['saved'];

export function VoiceSection() {
  const { strings, due } = useLocalisation();
  const latest = useLatestStrings();
  const theme = useTheme();
  const { client, person, active, handle, announce } = useSession();
  const report = useReport();
  const { question, outdate } = useNewestAnswer(active);
  const [view, setView] = useState<VoiceView>();
  // `lost`: the connection above says the same already, so it is not repeated here.
  const [error, setError] = useState<ErrorCode | 'lost'>();
  const [saving, setSaving] = useState(false);
  const texts = strings.voice;

  const load = useCallback(async (say = false) => {
    const counts = question();
    try {
      const next = await client.voice();
      if (!counts()) return;
      setView(next);
      setError(undefined);
    } catch (cause) {
      const code = say ? report(cause) : handle(cause);
      if (counts()) setError(!say && (code === 'offline' || code === 'timeout') ? 'lost' : code);
    }
  }, [client, question, handle, report]);

  useFocusEffect(
    useCallback(() => {
      void load();
      return onReturn(() => void load());
    }, [load]),
  );

  async function save(change: Change) {
    const calls = { agree: client.agreeToVoice, pause: client.pauseVoice, resume: client.resumeVoice, withdraw: client.withdrawVoice };
    setSaving(true);
    setError(undefined);
    try {
      const next = await calls[change]();
      // An answer from before the change would show the earlier state again.
      outdate();
      setView(next);
      announce(latest.current.voice.saved[change]);
    } catch (cause) {
      const code = report(cause);
      // It may have been stored all the same. The core knows.
      const now = active() ? await client.voice().catch(() => undefined) : undefined;
      outdate();
      if (now) setView(now);
      setError(code);
    } finally {
      setSaving(false);
    }
  }

  function askWithdraw() {
    Alert.alert(texts.withdrawTitle, texts.withdrawText, [
      { text: strings.common.cancel, style: 'cancel' },
      { text: texts.confirm, style: 'destructive', onPress: () => active() && void save('withdraw') },
    ]);
  }

  const agreed = view?.status === 'on' || view?.status === 'paused';
  const reload = <NativeButton kind="quiet" wide label={texts.reload} disabled={saving} onPress={() => void load(true)} />;

  return (
    <>
      <SectionTitle>{texts.title}</SectionTitle>
      <Card>
        {error && (error === 'lost' ? <Muted>{texts.lost}</Muted> : <Notice>{strings.errors[error]}</Notice>)}
        {error && reload}
        {!view && !error && <Loading />}
        {view && (
          <>
            <AppText style={{ color: theme.text, fontSize: 16, lineHeight: 22 }}>{stateOf(view, texts)}</AppText>
            {view.status === 'on' && view.samples === 0 && <Muted>{texts.introduce(person.name)}</Muted>}
            {agreed && view.agreed_at !== null && view.agreed_via !== null && (
              <Muted>{texts.agreed(due(view.agreed_at), texts.ways[view.agreed_via])}</Muted>
            )}
            {!agreed && view.can_agree && (view.asks_for === VOICE_TERMS ? (
              <>
                <Muted>{texts.terms}</Muted>
                <NativeButton wide label={texts.agree} disabled={saving} onPress={() => void save('agree')} />
              </>
            ) : (
              <Notice>{texts.otherTerms}</Notice>
            ))}
            {agreed && (
              <NativeButton
                kind="quiet"
                wide
                label={view.status === 'on' ? texts.pause : texts.resume}
                disabled={saving}
                onPress={() => void save(view.status === 'on' ? 'pause' : 'resume')}
              />
            )}
            {view.status !== 'off' && (
              <NativeButton kind="danger" wide label={agreed ? texts.withdraw : texts.remove} disabled={saving} onPress={askWithdraw} />
            )}
          </>
        )}
      </Card>
    </>
  );
}

function stateOf(view: VoiceView, texts: typeof voiceDe): string {
  if (view.can_agree) return texts.states[view.status];
  return view.samples > 0 ? `${texts.child} ${texts.childStored}` : texts.child;
}
