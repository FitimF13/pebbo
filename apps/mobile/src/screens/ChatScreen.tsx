import { useEffect, useRef, useState } from 'react';
import { FlatList, KeyboardAvoidingView, Platform, StyleSheet, Text, TextInput, View, type TextInputInstance } from 'react-native';
import * as Haptics from 'expo-haptics';
import type { Expression } from '@pebbo/contracts';
import { useReducedMotion } from '../accessibility';
import { appendMessages, markFailed, myMessage, pebboMessage, sentAgain, withoutMessage, type ChatMessage } from '../chat';
import { DueReminders } from '../components/DueReminders';
import { Face } from '../components/Face';
import { NativeButton } from '../components/NativeButton';
import { Ring } from '../components/Ring';
import { Screen } from '../components/Screen';
import { AppText, Done, Muted, Title } from '../components/ui';
import { useLatestStrings, useStrings } from '../i18n';
import { useKeyboardOpen } from '../keyboard';
import { useNotifications } from '../notifications';
import { usePebbos } from '../pebbos';
import { useReport, useSession } from '../session';
import { column, radius, TOUCH, useTheme } from '../theme';

// How long Pebbo keeps the face of its last answer.
const EMOTION_MS = 6000;

export function ChatScreen() {
  const theme = useTheme();
  const strings = useStrings();
  const latest = useLatestStrings();
  const { client, person, demo, announce } = useSession();
  const report = useReport();
  const { reachable } = useNotifications();
  const pebbos = usePebbos();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [text, setText] = useState('');
  const [thinking, setThinking] = useState(false);
  const [expression, setExpression] = useState<Expression>('neutral');
  const list = useRef<FlatList<ChatMessage>>(null);
  const input = useRef<TextInputInstance>(null);
  const reduced = useReducedMotion();
  const keyboardOpen = useKeyboardOpen();

  useEffect(() => {
    if (expression === 'neutral' || expression === 'thinking') return;
    const timer = setTimeout(() => setExpression('neutral'), EMOTION_MS);
    return () => clearTimeout(timer);
  }, [expression]);

  async function send(message: ChatMessage) {
    if (!message.text || thinking) return;
    setMessages((current) => appendMessages(current, message));
    setThinking(true);
    setExpression('thinking');
    void Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light);
    try {
      const reply = pebboMessage(await client.chat(message));
      setMessages((current) => appendMessages(current, reply.message));
      setExpression(reply.emotion);
      announce(spoken('Pebbo', reply.message, latest.current.chat.done));
    } catch (error) {
      const code = report(error);
      setMessages((current) => markFailed(current, message.id, code));
      setExpression('sad');
    } finally {
      setThinking(false);
    }
  }

  function submit() {
    if (!text.trim() || thinking) return;
    setText('');
    void send(myMessage(text));
  }

  function resend(message: ChatMessage) {
    setMessages((current) => withoutMessage(current, message.id));
    void send(sentAgain(message));
  }

  function suggest(suggestion: string) {
    setText(suggestion);
    input.current?.focus();
  }

  /** What the person has begun to write stays, below the message. */
  function rewrite(message: string) {
    setText((draft) => (draft.trim() ? `${message}\n${draft}` : message));
    input.current?.focus();
  }

  const suggestions = (
    <View style={styles.suggestions}>
      {strings.chat.suggestions.map((suggestion) => (
        <NativeButton
          key={suggestion}
          kind="quiet"
          wide
          label={suggestion}
          onPress={() => suggest(suggestion)}
        />
      ))}
    </View>
  );

  const status = thinking
    ? strings.chat.thinking
    : reachable
      ? strings.chat.greeting(person.name)
      : strings.chat.unreachable;

  return (
    <KeyboardAvoidingView behavior="padding" style={[styles.fill, { backgroundColor: theme.background }]}>
      {/* The native tab bar floats over the screen. While the keyboard covers it, its inset would be a gap. */}
      <Screen top bottom={!keyboardOpen} style={column}>
        <View style={styles.header}>
          {messages.length > 0 && <Face expression={expression} size={64} />}
          <View style={styles.headerText}>
            <Title>{(pebbos?.several && pebbos.names[pebbos.shown]) || 'Pebbo'}</Title>
            <Muted>{status}</Muted>
          </View>
        </View>
        <Ring active={thinking} />

        <FlatList
          ref={list}
          style={styles.fill}
          data={messages}
          keyExtractor={(message) => message.id}
          contentContainerStyle={styles.messages}
          keyboardDismissMode={Platform.OS === 'ios' ? 'interactive' : 'on-drag'}
          keyboardShouldPersistTaps="handled"
          onContentSizeChange={() => messages.length > 0 && list.current?.scrollToEnd({ animated: !reduced })}
          ListHeaderComponent={<DueReminders />}
          ListEmptyComponent={
            <View style={styles.empty}>
              <Face expression={expression} size={150} />
              <Muted centred>{demo ? strings.demo.chat : strings.chat.empty}</Muted>
              {suggestions}
            </View>
          }
          // The demo answers nothing else, so there they stay.
          {...(demo && messages.length > 0 ? { ListFooterComponent: suggestions } : {})}
          renderItem={({ item }) => (
            <Bubble message={item} onResend={thinking ? undefined : () => resend(item)} onRewrite={() => rewrite(item.text)} />
          )}
        />

        <View style={[styles.composer, { backgroundColor: theme.card, borderColor: theme.cardBorder }]}>
          <TextInput
            ref={input}
            accessibilityLabel={strings.chat.placeholder}
            value={text}
            onChangeText={setText}
            placeholder={strings.chat.placeholder}
            placeholderTextColor={theme.muted}
            selectionColor={theme.accent}
            keyboardAppearance={theme.dark ? 'dark' : 'light'}
            multiline
            maxLength={1000}
            style={[styles.input, { color: theme.text }]}
            onSubmitEditing={submit}
            submitBehavior="submit"
            returnKeyType="send"
          />
          <NativeButton icon="send" label={strings.chat.send} disabled={!text.trim() || thinking} onPress={submit} />
        </View>
      </Screen>
    </KeyboardAvoidingView>
  );
}

/** A message as the screen reader says it, with a pause between its parts. */
function spoken(who: string, message: ChatMessage, done: string): string {
  return [`${who}: ${message.text}`, ...message.actions.map((action) => `${done}: ${action}`)].join('\n');
}

function Bubble({
  message,
  onResend,
  onRewrite,
}: {
  message: ChatMessage;
  onResend: (() => void) | undefined;
  onRewrite: () => void;
}) {
  const theme = useTheme();
  const strings = useStrings();
  const mine = message.from === 'me';
  return (
    <View style={[styles.message, mine ? styles.mine : styles.theirs]}>
      <View
        accessible
        accessibilityLabel={spoken(mine ? strings.chat.me : 'Pebbo', message, strings.chat.done)}
        style={[styles.parts, mine ? styles.mine : styles.theirs]}
      >
        {(message.text !== '' || mine) && (
          <View
            style={[
              styles.bubble,
              mine
                ? { backgroundColor: theme.myBubble, borderBottomRightRadius: 6 }
                : { backgroundColor: theme.card, borderColor: theme.cardBorder, borderWidth: StyleSheet.hairlineWidth, borderBottomLeftRadius: 6 },
            ]}
          >
            <Text selectable style={[styles.bubbleText, { color: mine ? theme.myBubbleText : theme.text }]}>
              {message.text}
            </Text>
          </View>
        )}
        {message.actions.map((action, index) => (
          <Done key={index}>{action}</Done>
        ))}
      </View>
      {message.failed && (
        <>
          <AppText style={[styles.failed, { color: theme.dangerText }]}>{strings.errors[message.failed]}</AppText>
          {message.failed === 'unclear' ? (
            <NativeButton kind="quiet" label={strings.chat.rewrite} onPress={onRewrite} />
          ) : (
            <NativeButton kind="quiet" label={strings.chat.resend} disabled={!onResend} onPress={() => onResend?.()} />
          )}
        </>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  fill: { flex: 1 },
  header: { flexDirection: 'row', alignItems: 'center', gap: 14, paddingHorizontal: 20, paddingVertical: 10 },
  headerText: { flexShrink: 1 },
  messages: { padding: 16, gap: 12, flexGrow: 1 },
  empty: { flexGrow: 1, alignItems: 'center', justifyContent: 'center', gap: 20, paddingVertical: 24 },
  suggestions: { alignSelf: 'stretch', gap: 10 },
  message: { gap: 6, maxWidth: '88%' },
  parts: { gap: 6 },
  mine: { alignSelf: 'flex-end', alignItems: 'flex-end' },
  theirs: { alignSelf: 'flex-start', alignItems: 'flex-start' },
  bubble: { paddingHorizontal: 15, paddingVertical: 10, borderRadius: radius.bubble, borderCurve: 'continuous' },
  bubbleText: { fontSize: 17, lineHeight: 23 },
  failed: { fontSize: 14, lineHeight: 19, textAlign: 'right' },
  composer: {
    flexDirection: 'row',
    alignItems: 'flex-end',
    gap: 6,
    marginHorizontal: 12,
    marginBottom: 10,
    marginTop: 4,
    padding: 5,
    paddingLeft: 18,
    borderRadius: 30,
    borderCurve: 'continuous',
    borderWidth: StyleSheet.hairlineWidth,
  },
  input: { flex: 1, fontSize: 17, minHeight: TOUCH, maxHeight: 160, paddingVertical: 13 },
});
