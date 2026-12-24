import { useCallback, useState, type ReactElement } from 'react';
import { Alert, FlatList, Platform, RefreshControl, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-screens/experimental';
import { useFocusEffect, useNavigation, type NavigationProp } from '@react-navigation/native';
import { NativeButton } from '../components/NativeButton';
import { Card, EmptyState, Loading, Notice } from '../components/ui';
import type { ErrorCode } from '../errors';
import { useLatestStrings, useStrings } from '../i18n';
import type { TabParams } from '../navigation';
import { useReport, useSession } from '../session';
import { useSingleRun } from '../singleRun';
import { column, useTheme } from '../theme';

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
  const { announce } = useSession();
  const report = useReport();
  const navigation = useNavigation<NavigationProp<TabParams>>();
  const [values, setValues] = useState<T[]>();
  const [refreshing, setRefreshing] = useState(false);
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

  useFocusEffect(
    useCallback(() => {
      void refresh();
    }, [refresh]),
  );

  async function pull() {
    setRefreshing(true);
    await refresh();
    setRefreshing(false);
  }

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
      { text: texts.remove, style: 'destructive', onPress: () => void removeNow(value, item.id) },
    ]);
  }

  const retry = {
    label: running ? strings.common.loading : strings.common.retry,
    disabled: running,
    onPress: () => void refresh(),
  };

  function placeholder() {
    if (values) {
      const openChat = { label: strings.common.openChat, onPress: () => navigation.navigate('Chat') };
      return <EmptyState face="curious" title={texts.emptyTitle} text={texts.empty} action={openChat} />;
    }
    return error ? <EmptyState face="sad" text={strings.errors[error]} action={retry} /> : <Loading />;
  }

  return (
    // iOS insets the list for the tab bar itself, on Android the screen has to.
    <SafeAreaView edges={{ bottom: Platform.OS === 'android' }}>
      <FlatList
        contentInsetAdjustmentBehavior="automatic"
        style={{ backgroundColor: theme.background }}
        contentContainerStyle={styles.content}
        data={values ?? []}
        keyExtractor={(value) => String(toItem(value).id)}
        refreshControl={
          <RefreshControl refreshing={refreshing} onRefresh={() => void pull()} tintColor={theme.accent} colors={[theme.accent]} />
        }
        ListHeaderComponent={
          <View style={styles.header}>
            {header}
            {error && values && <Notice action={retry}>{`${strings.errors[error]} ${strings.common.stale}`}</Notice>}
          </View>
        }
        ListEmptyComponent={placeholder}
        renderItem={({ item: value }) => {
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
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  content: { ...column, padding: 16, gap: 10, flexGrow: 1 },
  header: { gap: 12 },
  item: { flexDirection: 'row', alignItems: 'center', gap: 12 },
  itemText: { flex: 1, gap: 4 },
  removing: { opacity: 0.5 },
  title: { fontSize: 17, lineHeight: 23 },
  meta: { fontSize: 14, lineHeight: 19 },
});
