/** How Pebbo reaches this person (docs/delivery.md). Every value shown is the core's own answer. */
import { useCallback, useState } from 'react';
import { Switch, View } from 'react-native';
import { useFocusEffect } from '@react-navigation/native';
import type { DeliverySettings, DeliveryView, QuietMode } from '@pebbo/contracts';
import { Choice } from '../components/Choice';
import { NativeButton } from '../components/NativeButton';
import { AppText, Card, Field, Loading, Muted, Notice, SectionTitle } from '../components/ui';
import type { ErrorCode } from '../errors';
import { useLatestStrings, useLocalisation } from '../i18n';
import { onReturn, useNewestAnswer } from '../polling';
import { useReport, useSession } from '../session';
import { TOUCH, useTheme } from '../theme';

const QUIET_MODES: QuietMode[] = ['household', 'own', 'off'];
const WAIT_MINUTES = [1, 3, 10, 30];
const AWAY_MINUTES = 8 * 60;

/** "7:00" and "22.30" as the core wants them, or `undefined`. */
export function clockTime(typed: string): string | undefined {
  const [, hour = '', minute = ''] = /^\s*(\d{1,2})[:.](\d{2})\s*$/.exec(typed) ?? [];
  return hour && Number(hour) < 24 && Number(minute) < 60 ? `${hour.padStart(2, '0')}:${minute}` : undefined;
}

export function DeliverySection() {
  const { strings, due } = useLocalisation();
  const latest = useLatestStrings();
  const { client, active, handle, announce } = useSession();
  const report = useReport();
  const { question, outdate } = useNewestAnswer(active);
  const [view, setView] = useState<DeliveryView>();
  // `lost`: the connection above says the same already, so it is not repeated here.
  const [error, setError] = useState<ErrorCode | 'lost'>();
  const [saving, setSaving] = useState(false);
  /** Counts the changes that failed. A picker on iOS keeps what was tapped, so it is built anew after each. */
  const [failures, setFailures] = useState(0);
  const texts = strings.settings.delivery;

  const load = useCallback(async (say = false) => {
    const counts = question();
    try {
      const next = await client.delivery();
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

  async function save(change: () => Promise<DeliveryView>) {
    setSaving(true);
    setError(undefined);
    try {
      const next = await change();
      // An answer from before the change would show the earlier setting again.
      outdate();
      setView(next);
      announce(latest.current.settings.delivery.saved);
    } catch (cause) {
      const code = report(cause);
      // It may have been stored all the same. The core knows.
      const now = active() ? await client.delivery().catch(() => undefined) : undefined;
      outdate();
      if (now) setView(now);
      setFailures((count) => count + 1);
      setError(code);
    } finally {
      setSaving(false);
    }
  }

  const retry = { label: strings.common.retry, disabled: saving, onPress: () => void load(true) };

  return (
    <>
      <SectionTitle>{texts.title}</SectionTitle>
      <Card>
        {error && error !== 'lost' && <Notice action={retry}>{strings.errors[error]}</Notice>}
        {error === 'lost' && (
          <>
            <Muted>{texts.lost}</Muted>
            <NativeButton kind="quiet" wide {...retry} />
          </>
        )}
        {!view && !error && <Loading />}
        {view && (
          <>
            <Muted>{texts.hint}</Muted>
            <Muted>{texts.places[view.presence.place] ?? texts.places.unknown}</Muted>
            <Toggle
              label={texts.away}
              value={view.settings.away}
              disabled={saving}
              onChange={(away) => void save(() => client.setAway({ away }))}
            />
            <Muted>{view.settings.away_until === null ? texts.awayHint : texts.awayUntil(due(view.settings.away_until))}</Muted>
            {view.settings.away && view.settings.away_until === null && (
              <NativeButton
                kind="quiet"
                wide
                label={texts.awayFor}
                disabled={saving}
                onPress={() => void save(() => client.setAway({ away: true, minutes: AWAY_MINUTES }))}
              />
            )}
            <Toggle
              label={texts.speak}
              value={view.settings.speak}
              disabled={saving}
              onChange={(speak) => void save(() => client.changeDelivery({ speak }))}
            />
            <Wait
              key={`wait ${failures}`}
              seconds={view.settings.escalate_seconds}
              disabled={saving}
              onChange={(escalate_seconds) => void save(() => client.changeDelivery({ escalate_seconds }))}
            />
            <Quiet
              // What was typed holds until the core has other hours.
              key={Object.values(view.settings.quiet).join()}
              quiet={view.settings.quiet}
              failures={failures}
              disabled={saving}
              onChange={(quiet) => void save(() => client.changeDelivery({ quiet }))}
            />
          </>
        )}
      </Card>
    </>
  );
}

function Toggle({ label, value, disabled, onChange }: { label: string; value: boolean; disabled: boolean; onChange(value: boolean): void }) {
  const theme = useTheme();
  return (
    <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: 16, minHeight: TOUCH }}>
      {/* The switch carries the label for the screen reader, so it is not read twice. */}
      <View accessibilityElementsHidden importantForAccessibility="no-hide-descendants" style={{ flexShrink: 1 }}>
        <Label>{label}</Label>
      </View>
      <Switch
        accessibilityLabel={label}
        value={value}
        disabled={disabled}
        onValueChange={onChange}
        trackColor={{ false: theme.cardBorder, true: theme.accent }}
      />
    </View>
  );
}

function Label({ children }: { children: string }) {
  const theme = useTheme();
  return <AppText style={{ color: theme.text, fontSize: 16, lineHeight: 22, fontWeight: '600' }}>{children}</AppText>;
}

function Wait({ seconds, disabled, onChange }: { seconds: number; disabled: boolean; onChange(seconds: number): void }) {
  const { strings } = useLocalisation();
  const texts = strings.settings.delivery;
  // Someone may have set another time through the API. It is offered as well, not replaced.
  const minutes = WAIT_MINUTES.some((minute) => minute * 60 === seconds)
    ? WAIT_MINUTES
    : [...WAIT_MINUTES, Math.round(seconds / 6) / 10].sort((a, b) => a - b);
  const selected = minutes.findIndex((minute) => Math.abs(minute * 60 - seconds) <= 3);
  return (
    <>
      <Label>{texts.wait}</Label>
      <Choice
        label={texts.wait}
        values={minutes.map(texts.minutes)}
        selected={selected}
        disabled={disabled}
        onChange={(index) => {
          const minute = minutes[index];
          if (minute !== undefined && index !== selected) onChange(minute * 60);
        }}
      />
      <Muted>{texts.waitHint}</Muted>
    </>
  );
}

function Quiet({ quiet, failures, disabled, onChange }: {
  quiet: DeliverySettings['quiet'];
  failures: number;
  disabled: boolean;
  onChange(quiet: { mode: 'household' | 'off' } | { mode: 'own'; start: string; end: string }): void;
}) {
  const { strings } = useLocalisation();
  const { announce } = useSession();
  const texts = strings.settings.delivery;
  // What was tapped is shown until the change failed. Then it is the core's again.
  const [tapped, setTapped] = useState({ mode: quiet.mode, failures });
  const mode = tapped.failures === failures ? tapped.mode : quiet.mode;
  const [start, setStart] = useState(quiet.start ?? '22:00');
  const [end, setEnd] = useState(quiet.end ?? '07:00');
  const [wrong, setWrong] = useState(false);

  function choose(chosen: QuietMode | undefined) {
    if (!chosen || chosen === mode) return;
    setTapped({ mode: chosen, failures });
    // Own hours count only once they are saved.
    if (chosen !== 'own') onChange({ mode: chosen });
  }

  function saveOwn() {
    const hours = { start: clockTime(start), end: clockTime(end) };
    if (!hours.start || !hours.end) {
      setWrong(true);
      announce(texts.timeWrong);
      return;
    }
    setWrong(false);
    onChange({ mode: 'own', start: hours.start, end: hours.end });
  }

  return (
    <>
      <Label>{texts.quiet}</Label>
      <Choice
        key={failures}
        label={texts.quiet}
        values={QUIET_MODES.map((each) => texts.quietModes[each])}
        selected={QUIET_MODES.indexOf(mode)}
        disabled={disabled}
        onChange={(index) => choose(QUIET_MODES[index])}
      />
      <Muted>{quiet.start && quiet.end ? texts.quietNow(quiet.start, quiet.end) : texts.quietNone}</Muted>
      {mode === 'own' && (
        <>
          <Field label={texts.start} hint={texts.timeHint} value={start} onChangeText={setStart} inputMode="text" maxLength={5} />
          <Field label={texts.end} hint={texts.timeHint} value={end} onChangeText={setEnd} inputMode="text" maxLength={5} />
          {wrong && <Notice>{texts.timeWrong}</Notice>}
          <NativeButton kind="quiet" wide label={texts.save} disabled={disabled} onPress={saveOwn} />
        </>
      )}
    </>
  );
}
