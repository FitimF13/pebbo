import { useCallback, useRef, useState, type ReactElement } from 'react';
import { Alert, StyleSheet, Text, View } from 'react-native';
import { useNavigation, type NavigationProp } from '@react-navigation/native';
import { NativeButton } from '../components/NativeButton';
import { RefreshedList } from '../components/RefreshedList';
import { Card, EmptyState, Field, Notice } from '../components/ui';
import type { ErrorCode } from '../errors';
import { useLatestStrings, useStrings } from '../i18n';
import type { TabParams } from '../navigation';
import { useReport, useSession } from '../session';
import { useSingleRun } from '../singleRun';
import { useTheme } from '../theme';

export interface ListItem {
  id: number;
  title: string;
  meta?: string;
}

/** Something else the person can do with an entry, with one tap. */
interface Step {
  label: string;
  run(): Promise<unknown>;
  /** What the screen reader says afterwards. */
  done: string;
}

/** Changing an entry in place. The core takes it only for the entry as it was shown when that began. */
interface Editing<T> {
  /** What the fields hold at first, or `undefined` for an entry nobody can change. */
  start(value: T): Draft | undefined;
  /** Why this cannot be saved yet. */
  problem?(draft: Draft): string | undefined;
  save(value: T, draft: Draft): Promise<unknown>;
  maxLength: number;
  /** The label and the hint of a second field, if there is one. */
  day?: { label: string; hint: string };
}

export interface Draft {
  text: string;
  day: string;
}

interface Props<T> {
  load(): Promise<T[]>;
  toItem(value: T): ListItem;
  remove(value: T): Promise<void>;
  /** Which of the app's texts belong to this list. */
  area: 'reminders' | 'memories' | 'lists';
  step?(value: T): Step;
  editing?: Editing<T>;
  header?: ReactElement;
}

/** A list from the core that can be refreshed and whose entries can be removed. */
export function ListScreen<T>({ load, toItem, remove, area, step, editing, header }: Props<T>) {
  const theme = useTheme();
  const strings = useStrings();
  const latest = useLatestStrings();
  const texts = strings[area];
  const { active, announce } = useSession();
  const report = useReport();
  const navigation = useNavigation<NavigationProp<TabParams>>();
  const [values, setValues] = useState<T[]>();
  const [busy, setBusy] = useState<number>();
  const [error, setError] = useState<ErrorCode>();
  /** Why the last change was not carried out, although the list is up to date. */
  const [problem, setProblem] = useState<ErrorCode>();
  const [edit, setEdit] = useState<{ value: T; draft: Draft; wrong?: string }>();
  /** The newest list, also for what began before it arrived. */
  const newest = useRef<T[]>([]);
  /** A second tap can come before the buttons rest. It would send a version that is already outdated. */
  const working = useRef(false);

  const ask = useCallback(async () => {
    try {
      newest.current = await load();
      setValues(newest.current);
      setError(undefined);
    } catch (cause) {
      setError(report(cause));
    }
  }, [load, report]);
  const { run: refresh, settled, running } = useSingleRun(ask);

  /** Returns whether the core did it, or nothing while it does something else. If the entry had changed, the list shows how it is now. */
  async function carryOut(id: number, work: () => Promise<unknown>, done: () => string, gone = false): Promise<boolean | undefined> {
    if (working.current) return undefined;
    working.current = true;
    setBusy(id);
    setProblem(undefined);
    try {
      await work();
      // A list that was asked for before may still show what was.
      await settled();
      if (gone) setValues((current) => current?.filter((other) => toItem(other).id !== id));
      announce(done());
      await refresh();
      return true;
    } catch (cause) {
      const code = report(cause);
      if (code === 'changed') {
        await settled();
        await refresh();
        setProblem(code);
      } else {
        setError(code);
      }
      return false;
    } finally {
      working.current = false;
      setBusy(undefined);
    }
  }

  async function save({ value, draft }: { value: T; draft: Draft }, { save: send, problem: check }: Editing<T>) {
    const wrong = check?.(draft);
    if (wrong) {
      setEdit({ value, draft, wrong });
      announce(wrong);
      return;
    }
    const { id } = toItem(value);
    const worked = await carryOut(id, () => send(value, draft), () => latest.current.common.changed);
    if (worked === undefined) return;
    if (worked) return setEdit(undefined);
    // What was typed stays. Saving again counts for the entry as it is shown by then.
    const now = newest.current.find((other) => toItem(other).id === id);
    setEdit(now && { value: now, draft });
  }

  function confirmRemove(value: T) {
    const item = toItem(value);
    Alert.alert(texts.confirm, item.title, [
      { text: strings.common.cancel, style: 'cancel' },
      { text: texts.remove, style: 'destructive', onPress: () => active() && void carryOut(item.id, () => remove(value), () => latest.current[area].removed, true) },
    ]);
  }

  const openChat = { label: strings.common.openChat, onPress: () => navigation.navigate('Chat') };

  return (
    <RefreshedList
      values={values}
      error={error}
      refresh={refresh}
      running={running}
      idOf={(value) => toItem(value).id}
      header={
        <>
          {header}
          {problem && problem !== error && <Notice>{strings.errors[problem]}</Notice>}
        </>
      }
      empty={<EmptyState face="curious" title={texts.emptyTitle} text={texts.empty} action={openChat} />}
      renderItem={(value) => {
        const item = toItem(value);
        const resting = busy !== undefined;
        const next = step?.(value);
        const start = editing?.start(value);
        const open = edit && toItem(edit.value).id === item.id ? edit : undefined;
        const change = (draft: Partial<Draft>) => open && setEdit({ ...open, draft: { ...open.draft, ...draft } });
        return (
          <Card style={busy === item.id && styles.busy}>
            <View style={styles.item}>
              <View accessible style={styles.itemText}>
                <Text style={[styles.title, { color: theme.text }]}>{item.title}</Text>
                {item.meta && <Text style={[styles.meta, { color: theme.muted }]}>{item.meta}</Text>}
              </View>
              <NativeButton
                kind="danger"
                icon="trash"
                label={`${texts.remove}: ${item.title}`}
                disabled={resting}
                onPress={() => confirmRemove(value)}
              />
            </View>
            {open && editing ? (
              <>
                <Field
                  label={strings.common.text}
                  value={open.draft.text}
                  onChangeText={(text) => change({ text })}
                  maxLength={editing.maxLength}
                  editable={!resting}
                  autoFocus
                />
                {editing.day && (
                  <Field {...editing.day} value={open.draft.day} onChangeText={(day) => change({ day })} maxLength={12} editable={!resting} />
                )}
                {open.wrong && <Notice>{open.wrong}</Notice>}
                <View style={styles.actions}>
                  <NativeButton kind="quiet" label={strings.common.cancel} disabled={resting} onPress={() => setEdit(undefined)} />
                  <NativeButton
                    label={strings.common.save}
                    disabled={resting || !open.draft.text.trim()}
                    onPress={() => void save(open, editing)}
                  />
                </View>
              </>
            ) : (
              (next || start) && (
                <View style={styles.actions}>
                  {next && (
                    <NativeButton
                      kind="quiet"
                      label={next.label}
                      spoken={`${next.label}: ${item.title}`}
                      disabled={resting}
                      onPress={() => void carryOut(item.id, next.run, () => next.done)}
                    />
                  )}
                  {start && (
                    <NativeButton
                      kind="quiet"
                      label={strings.common.change}
                      spoken={`${strings.common.change}: ${item.title}`}
                      disabled={resting}
                      onPress={() => setEdit({ value, draft: start })}
                    />
                  )}
                </View>
              )
            )}
          </Card>
        );
      }}
    />
  );
}

const styles = StyleSheet.create({
  item: { flexDirection: 'row', alignItems: 'center', gap: 12 },
  itemText: { flex: 1, gap: 4 },
  busy: { opacity: 0.5 },
  actions: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', gap: 12 },
  title: { fontSize: 17, lineHeight: 23 },
  meta: { fontSize: 14, lineHeight: 19 },
});
