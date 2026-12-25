import { useCallback, useState, type ReactElement, type ReactNode } from 'react';
import { FlatList, RefreshControl, StyleSheet, View } from 'react-native';
import { useFocusEffect } from '@react-navigation/native';
import type { ErrorCode } from '../errors';
import { useStrings } from '../i18n';
import { column, useTheme } from '../theme';
import { Screen } from './Screen';
import { EmptyState, Loading, Notice } from './ui';

interface Props<T> {
  /** `undefined` until the first answer. */
  values: T[] | undefined;
  /** Why the last question failed. The values from before stay, marked as such. */
  error: ErrorCode | undefined;
  refresh(): Promise<void>;
  running: boolean;
  /** A number names one entry for good, so a card never turns into another one under a finger. */
  idOf(value: T): number;
  header?: ReactNode;
  empty: ReactElement;
  renderItem(value: T, index: number): ReactElement;
}

/** A screen with a list from the core. It asks each time it is opened, when it is pulled, and again after an error. */
export function RefreshedList<T>({ values, error, refresh, running, idOf, header, empty, renderItem }: Props<T>) {
  const theme = useTheme();
  const strings = useStrings();
  const [pulled, setPulled] = useState(false);

  useFocusEffect(
    useCallback(() => {
      void refresh();
    }, [refresh]),
  );

  async function pull() {
    setPulled(true);
    await refresh();
    setPulled(false);
  }

  const retry = {
    label: running ? strings.common.loading : strings.common.retry,
    disabled: running,
    onPress: () => void refresh(),
  };

  function placeholder() {
    if (values) return empty;
    return error ? <EmptyState face="sad" text={strings.errors[error]} action={retry} /> : <Loading />;
  }

  return (
    <Screen>
      <FlatList
        contentInsetAdjustmentBehavior="automatic"
        style={{ backgroundColor: theme.background }}
        contentContainerStyle={styles.content}
        data={values ?? []}
        keyExtractor={(value) => String(idOf(value))}
        refreshControl={
          <RefreshControl refreshing={pulled} onRefresh={() => void pull()} tintColor={theme.accent} colors={[theme.accent]} />
        }
        ListHeaderComponent={
          <View style={styles.header}>
            {header}
            {error && values && <Notice action={retry}>{`${strings.errors[error]} ${strings.common.stale}`}</Notice>}
          </View>
        }
        ListEmptyComponent={placeholder}
        renderItem={({ item, index }) => renderItem(item, index)}
      />
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { ...column, padding: 16, gap: 10, flexGrow: 1 },
  header: { gap: 12 },
});
