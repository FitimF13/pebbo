import { useCallback, useState, type ReactElement } from 'react';
import { Alert, StyleSheet, Text, View } from 'react-native';
import { useNavigation, type NavigationProp } from '@react-navigation/native';
import { NativeButton } from '../components/NativeButton';
import { RefreshedList } from '../components/RefreshedList';
import { Card, EmptyState } from '../components/ui';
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

interface Props<T> {
  load(): Promise<T[]>;
  toItem(value: T): ListItem;
  remove(value: T): Promise<void>;
  /** Which of the app's texts belong to this list. */
  area: 'reminders' | 'memories';
  header?: ReactElement;
}

/** A list from the core that can be refreshed and whose entries can be removed. */
export function ListScreen<T>({ load, toItem, remove, area, header }: Props<T>) {
  const theme = useTheme();
  const strings = useStrings();
  const latest = useLatestStrings();
  const texts = strings[area];
  const { active, announce } = useSession();
  const report = useReport();
  const navigation = useNavigation<NavigationProp<TabParams>>();
  const [values, setValues] = useState<T[]>();
  const [removing, setRemoving] = useState<number>();
  const [error, setError] = useState<ErrorCode>();

  const ask = useCallback(async () => {
    try {
      setValues(await load());
      setError(undefined);
    } catch (cause) {
      setError(report(cause));
    }
  }, [load, report]);
  const { run: refresh, settled, running } = useSingleRun(ask);

  async function removeNow(value: T, id: number) {
    setRemoving(id);
    try {
      await remove(value);
      // A list that was asked for before may still hold the entry.
      await settled();
      setValues((current) => current?.filter((other) => toItem(other).id !== id));
      announce(latest.current[area].removed);
      await refresh();
    } catch (cause) {
      setError(report(cause));
    } finally {
      setRemoving(undefined);
    }
  }

  function confirmRemove(value: T) {
    const item = toItem(value);
    Alert.alert(texts.confirm, item.title, [
      { text: strings.common.cancel, style: 'cancel' },
      { text: texts.remove, style: 'destructive', onPress: () => active() && void removeNow(value, item.id) },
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
      header={header}
      empty={<EmptyState face="curious" title={texts.emptyTitle} text={texts.empty} action={openChat} />}
      renderItem={(value) => {
        const item = toItem(value);
        return (
          <Card style={[styles.item, removing === item.id && styles.removing]}>
            <View accessible style={styles.itemText}>
              <Text style={[styles.title, { color: theme.text }]}>{item.title}</Text>
              {item.meta && <Text style={[styles.meta, { color: theme.muted }]}>{item.meta}</Text>}
            </View>
            <NativeButton
              kind="danger"
              icon="trash"
              label={`${texts.remove}: ${item.title}`}
              disabled={removing !== undefined}
              onPress={() => confirmRemove(value)}
            />
          </Card>
        );
      }}
    />
  );
}

const styles = StyleSheet.create({
  item: { flexDirection: 'row', alignItems: 'center', gap: 12 },
  itemText: { flex: 1, gap: 4 },
  removing: { opacity: 0.5 },
  title: { fontSize: 17, lineHeight: 23 },
  meta: { fontSize: 14, lineHeight: 19 },
});
