/**
 * The person's routines (docs/routines.md): see them, pause and resume them, delete them. Teaching and
 * changing stay in the chat. A decision counts only for the version shown here, and is sent once.
 */
import { useCallback, useState, type ReactNode } from 'react';
import { Alert, StyleSheet, Text, View } from 'react-native';
import { useNavigation, type NavigationProp } from '@react-navigation/native';
import type { AppRoutine } from '@pebbo/contracts';
import { NativeButton } from '../components/NativeButton';
import { RefreshedList } from '../components/RefreshedList';
import { Card, EmptyState, Muted, Notice } from '../components/ui';
import type { ErrorCode } from '../errors';
import { useLatestStrings, useLocalisation, useStrings } from '../i18n';
import type { TabParams } from '../navigation';
import { useNewestAnswer } from '../polling';
import { useReport, useSession } from '../session';
import { useSingleRun } from '../singleRun';
import { useTheme } from '../theme';

type Action = 'pause' | 'resume' | 'remove';

export function RoutineList({ header }: { header: ReactNode }) {
  const strings = useStrings();
  const latest = useLatestStrings();
  const { client, active, handle, announce } = useSession();
  const report = useReport();
  const navigation = useNavigation<NavigationProp<TabParams>>();
  const { question, outdate } = useNewestAnswer(active);
  const [list, setList] = useState<AppRoutine[]>();
  const [error, setError] = useState<ErrorCode>();
  /** Why the last decision was not carried out. */
  const [problem, setProblem] = useState<ErrorCode>();
  const [busy, setBusy] = useState<number>();
  const texts = strings.routines;

  const ask = useCallback(
    async (say: boolean) => {
      const counts = question();
      try {
        const next = await client.routines();
        if (!counts()) return;
        setList(next);
        setError(undefined);
      } catch (cause) {
        const code = say ? report(cause) : handle(cause);
        if (counts()) setError(code);
      }
    },
    [client, question, report, handle],
  );
  const { run: refresh, running } = useSingleRun(useCallback(() => ask(true), [ask]));

  async function act(routine: AppRoutine, action: Action) {
    setBusy(routine.id);
    setProblem(undefined);
    try {
      if (action === 'remove') await client.deleteRoutine(routine);
      else await client.setRoutine(routine, action === 'pause' ? 'paused' : 'active');
      announce(latest.current.routines.done[action]);
    } catch (cause) {
      setProblem(report(cause));
    }
    // A list that was asked for before may still show what was. Only the core knows what is now.
    outdate();
    if (active()) await ask(false);
    setBusy(undefined);
  }

  function confirmRemove(routine: AppRoutine) {
    Alert.alert(texts.confirm, routine.name, [
      { text: strings.common.cancel, style: 'cancel' },
      { text: texts.actions.remove, style: 'destructive', onPress: () => active() && void act(routine, 'remove') },
    ]);
  }

  return (
    <RefreshedList
      values={list}
      error={error}
      refresh={refresh}
      running={running}
      idOf={({ id }) => id}
      header={
        <>
          {header}
          {problem && problem !== error && <Notice>{strings.errors[problem]}</Notice>}
          {list && list.length > 0 && <Muted>{texts.hint}</Muted>}
        </>
      }
      empty={
        <EmptyState
          face="curious"
          title={texts.emptyTitle}
          text={texts.empty}
          action={{ label: strings.common.openChat, onPress: () => navigation.navigate('Chat') }}
        />
      }
      renderItem={(routine) => (
        <Routine
          routine={routine}
          resting={busy !== undefined}
          act={(action) => (action === 'remove' ? confirmRemove(routine) : void act(routine, action))}
        />
      )}
    />
  );
}

function Routine({ routine, resting, act }: { routine: AppRoutine; resting: boolean; act(action: Action): void }) {
  const theme = useTheme();
  const { strings, due } = useLocalisation();
  const { person } = useSession();
  const texts = strings.routines;
  const { name, description, status, blocked, resume, last_run: last } = routine;
  const lines = [
    blocked && status === 'active' ? texts.blocked : texts.states[status],
    ...(blocked && status !== 'active' ? [texts.blocked] : []),
    ...(routine.person.id === person.id ? [] : [texts.taughtBy(routine.person.name)]),
    last ? texts.lastRun(due(last.started_at), texts.results[last.result] ?? texts.otherResult) : texts.never,
    // Also a running one is skipped while the approval is missing. Who may resume matters only once it is paused.
    ...(status !== 'waiting' && resume === 'approval' ? [texts.needs.approval] : []),
    ...(status === 'paused' && resume === 'owner' ? [texts.needs.owner] : []),
  ];
  const change = status === 'active' ? 'pause' : status === 'paused' && resume === 'allowed' ? 'resume' : undefined;
  return (
    <Card>
      <View accessible style={styles.text}>
        <Text style={[styles.name, { color: theme.text }]}>{name}</Text>
        <Text style={[styles.description, { color: theme.text }]}>{description}</Text>
        {lines.map((line) => (
          <Muted key={line}>{line}</Muted>
        ))}
      </View>
      <View style={styles.actions}>
        {change && (
          <NativeButton
            kind="quiet"
            label={texts.actions[change]}
            spoken={`${texts.actions[change]}: ${name}`}
            disabled={resting}
            onPress={() => act(change)}
          />
        )}
        <NativeButton
          kind="danger"
          icon="trash"
          label={`${texts.actions.remove}: ${name}`}
          disabled={resting}
          onPress={() => act('remove')}
        />
      </View>
    </Card>
  );
}

const styles = StyleSheet.create({
  text: { gap: 4 },
  name: { fontSize: 18, lineHeight: 24, fontWeight: '700' },
  description: { fontSize: 16, lineHeight: 22 },
  actions: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 12 },
});
