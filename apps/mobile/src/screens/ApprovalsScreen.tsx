import { useCallback, useEffect, useState } from 'react';
import { FlatList, RefreshControl, StyleSheet, Text, View } from 'react-native';
import { useFocusEffect } from '@react-navigation/native';
import type { AppApproval } from '@pebbo/contracts';
import { isOpen, isOwn, outcomeText, useApprovals } from '../approvals';
import { actionOf, callOf, devicesOf, originOf, reasonOf, stateOf } from '../approvalText';
import { NativeButton } from '../components/NativeButton';
import { Screen } from '../components/Screen';
import { AppText, Card, EmptyState, Loading, Muted, Notice, Row, SectionTitle } from '../components/ui';
import { useLocalisation, useStrings } from '../i18n';
import { useSession } from '../session';
import { column, useTheme } from '../theme';

/** How long the buttons rest after something on the screen has moved. */
export const REST_MS = 700;

/** True right after `layout` changed, so a tap meant for what was there before reaches nothing. */
function useMoving(layout: string): boolean {
  const [settled, setSettled] = useState(layout);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(layout), REST_MS);
    return () => clearTimeout(timer);
  }, [layout]);
  return settled !== layout;
}

export function ApprovalsScreen() {
  const theme = useTheme();
  const strings = useStrings();
  const texts = strings.approvals;
  const { list, error, refresh, loading, deciding, outcome, dismiss } = useApprovals();
  const [pulled, setPulled] = useState(false);
  const moving = useMoving(
    [error, outcome?.approval.id, outcome?.refused, ...(list ?? []).map(({ id, status }) => `${id} ${status}`)].join(),
  );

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
    label: loading ? strings.common.loading : strings.common.retry,
    disabled: loading,
    onPress: () => void refresh(),
  };
  const firstClosed = list?.findIndex((approval) => !isOpen(approval));

  function placeholder() {
    if (list) return <EmptyState face="happy" title={texts.emptyTitle} text={texts.empty} />;
    return error ? <EmptyState face="sad" text={strings.errors[error]} action={retry} /> : <Loading />;
  }

  return (
    <Screen>
      <FlatList
        contentInsetAdjustmentBehavior="automatic"
        style={{ backgroundColor: theme.background }}
        contentContainerStyle={styles.content}
        data={list ?? []}
        // A number names one request for good, so a card never turns into another one under a finger.
        keyExtractor={({ id }) => String(id)}
        refreshControl={
          <RefreshControl refreshing={pulled} onRefresh={() => void pull()} tintColor={theme.accent} colors={[theme.accent]} />
        }
        ListHeaderComponent={
          <View style={styles.header}>
            {outcome && (
              <Notice
                good={!outcome.refused && ['done', 'denied', 'revoked'].includes(outcome.approval.status)}
                action={{ label: strings.common.ok, onPress: dismiss }}
              >
                {`${actionOf(outcome.approval, texts)}. ${outcomeText(outcome, texts)}`}
              </Notice>
            )}
            {error && list && <Notice action={retry}>{`${strings.errors[error]} ${strings.common.stale}`}</Notice>}
          </View>
        }
        ListEmptyComponent={placeholder}
        renderItem={({ item: approval, index }) => (
          <View style={styles.header}>
            {index === firstClosed && <SectionTitle>{texts.closed}</SectionTitle>}
            {isOpen(approval) ? <Waiting approval={approval} resting={moving || deciding !== undefined} /> : <Closed approval={approval} />}
          </View>
        )}
      />
    </Screen>
  );
}

/** One request with all of what would run, and what this person may do about it. */
function Waiting({ approval, resting }: { approval: AppApproval; resting: boolean }) {
  const theme = useTheme();
  const { strings, due } = useLocalisation();
  const { person } = useSession();
  const { decide, deciding } = useApprovals();
  const texts = strings.approvals;
  const action = actionOf(approval, texts);
  const reason = reasonOf(approval, texts);
  const origin = originOf(approval, texts);
  const { actor, requester, approver } = approval;
  const name = (someone: AppApproval['actor']) => someone.name || texts.gone;
  const end = isOwn(approval, person.id) ? texts.withdraw : texts.deny;
  const busy = deciding === approval.id;

  return (
    <Card style={approval.can_approve && { borderWidth: 2, borderColor: theme.glowStrong }}>
      <Text accessibilityRole="header" style={[styles.title, { color: theme.text }]}>
        {action}
      </Text>
      {devicesOf(approval, texts).map(({ label, value }, index) => (
        <Row key={index} label={label} value={value} />
      ))}
      <Row label={texts.asker} value={name(requester)} />
      {actor.id !== requester.id && <Row label={texts.rights} value={name(actor)} />}
      {origin && <Row label={texts.origin} value={origin} />}
      {approver.id !== person.id && <Row label={texts.approver} value={name(approver)} />}
      <Row label={texts.until} value={due(approval.expires_at)} />
      {reason && <Muted>{reason}</Muted>}
      <AppText accessibilityRole="header" style={[styles.exactly, { color: theme.muted }]}>
        {texts.exactly}
      </AppText>
      {callOf(approval, texts).map(({ label, value }, index) => (
        <Row key={index} label={label} value={value} />
      ))}
      {approval.arguments === null && <Muted>{texts.hidden}</Muted>}
      {approval.status === 'executing' && <Muted>{stateOf(approval, texts)}</Muted>}
      {busy && <Muted>{texts.sending}</Muted>}
      {approval.can_approve && (
        <NativeButton
          wide
          label={texts.approve}
          spoken={`${texts.approve}: ${action}`}
          disabled={resting}
          onPress={() => decide(approval, true)}
        />
      )}
      {approval.can_deny && (
        <NativeButton
          wide
          kind="quiet"
          label={end}
          spoken={`${end}: ${action}`}
          disabled={resting}
          onPress={() => decide(approval, false)}
        />
      )}
    </Card>
  );
}

function Closed({ approval }: { approval: AppApproval }) {
  const theme = useTheme();
  const { strings, due } = useLocalisation();
  const texts = strings.approvals;
  return (
    <Card>
      <View accessible style={styles.closed}>
        <Text style={[styles.name, { color: theme.text }]}>{actionOf(approval, texts)}</Text>
        <Muted>{stateOf(approval, texts)}</Muted>
        <Muted>{`${texts.asker}: ${approval.requester.name || texts.gone}, ${due(approval.decided_at ?? approval.created_at)}`}</Muted>
      </View>
    </Card>
  );
}

const styles = StyleSheet.create({
  content: { ...column, padding: 16, gap: 10, flexGrow: 1 },
  header: { gap: 10 },
  title: { fontSize: 20, lineHeight: 26, fontWeight: '700' },
  exactly: { fontSize: 14, lineHeight: 20, fontWeight: '600', marginTop: 4 },
  closed: { gap: 4 },
  name: { fontSize: 17, lineHeight: 23 },
});
