import { useEffect, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';
import type { AppApproval } from '@pebbo/contracts';
import { isDone, isOpen, isOwn, outcomeText, useApprovals } from '../approvals';
import { actionOf, callOf, devicesOf, originOf, reasonOf, stateOf } from '../approvalText';
import { NativeButton } from '../components/NativeButton';
import { RefreshedList } from '../components/RefreshedList';
import { AppText, Card, EmptyState, Muted, Notice, Row, SectionTitle } from '../components/ui';
import { useLocalisation, useStrings } from '../i18n';
import { useSession } from '../session';
import { useTheme } from '../theme';

/** How long the buttons rest after something on the screen has moved. */
const REST_MS = 700;

/** True right after `layout` changed, also back to what it was, so a tap meant for what was there before reaches nothing. */
function useMoving(layout: string): boolean {
  const [seen, setSeen] = useState({ layout, moving: true });
  if (seen.layout !== layout) setSeen({ layout, moving: true });
  useEffect(() => {
    const timer = setTimeout(() => setSeen({ layout, moving: false }), REST_MS);
    return () => clearTimeout(timer);
  }, [layout]);
  return seen.moving || seen.layout !== layout;
}

export function ApprovalsScreen() {
  const strings = useStrings();
  const texts = strings.approvals;
  const { list, error, refresh, loading, deciding, locked, outcome, dismiss } = useApprovals();
  // Everything that makes a line or a card appear or disappear.
  const moving = useMoving(
    [error, outcome?.approval.id, outcome?.refused, ...locked, ...(list ?? []).map(({ id, status }) => `${id} ${status}`)].join(),
  );

  const firstClosed = list?.findIndex((approval) => !isOpen(approval));

  return (
    <RefreshedList
      values={list}
      error={error}
      refresh={refresh}
      running={loading}
      idOf={({ id }) => id}
      header={
        outcome && (
          <Notice
            good={!outcome.refused && (isDone(outcome.approval) || isOpen(outcome.approval))}
            action={{ label: strings.common.ok, onPress: dismiss }}
          >
            {`${actionOf(outcome.approval, texts)}. ${outcomeText(outcome, texts)}`}
          </Notice>
        )
      }
      empty={<EmptyState face="happy" title={texts.emptyTitle} text={texts.empty} />}
      renderItem={(approval, index) => (
        <View style={styles.entry}>
          {index === firstClosed && <SectionTitle>{texts.closed}</SectionTitle>}
          {isOpen(approval) ? (
            <Waiting approval={approval} resting={moving || deciding !== undefined || locked.has(approval.id)} />
          ) : (
            <Closed approval={approval} />
          )}
        </View>
      )}
    />
  );
}

/** One request with all of what would run, and what this person may do about it. */
function Waiting({ approval, resting }: { approval: AppApproval; resting: boolean }) {
  const theme = useTheme();
  const { strings, due } = useLocalisation();
  const { person } = useSession();
  const { decide, deciding, locked } = useApprovals();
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
      {approval.status === 'executing' ? (
        <Muted>{stateOf(approval, texts)}</Muted>
      ) : (
        locked.has(approval.id) && <Muted>{texts.checking}</Muted>
      )}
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
  entry: { gap: 10 },
  title: { fontSize: 20, lineHeight: 26, fontWeight: '700' },
  exactly: { fontSize: 14, lineHeight: 20, fontWeight: '600', marginTop: 4 },
  closed: { gap: 4 },
  name: { fontSize: 17, lineHeight: 23 },
});
