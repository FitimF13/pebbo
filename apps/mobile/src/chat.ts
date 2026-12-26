/** The chat on the phone: messages as shown, built from the core's replies. */
import { isEmotion, type ChatResponse, type Emotion } from '@pebbo/contracts';
import { uuid } from 'expo';
import { didNothing, type ErrorCode } from './errors';

export interface ChatMessage {
  /** Random. The core knows a message by it when it is sent again (decision 200). */
  id: string;
  from: 'me' | 'pebbo';
  text: string;
  /** What Pebbo did, shown as small confirmations under its answer. */
  actions: string[];
  /** Why Pebbo did not answer this message. */
  failed?: ErrorCode;
  /** When it was first sent, in milliseconds. */
  sentAt: number;
  /** After one of the attempts nobody knew whether Pebbo got the message. */
  unsure?: boolean;
}

/**
 * Only the last messages stay on screen. The core keeps its own short history per phone. It knows more
 * ids than this (`KEPT_IDS` in core/src/pebbo/sent_messages.py).
 */
export const VISIBLE_MESSAGES = 50;

export function myMessage(text: string): ChatMessage {
  return { id: uuid.v4(), from: 'me', text: text.trim(), actions: [], sentAt: Date.now() };
}

/** Pebbo's answer as a message, and the feeling its face shows with it. */
export function pebboMessage(reply: ChatResponse): { message: ChatMessage; emotion: Emotion } {
  return {
    message: { id: uuid.v4(), from: 'pebbo', text: reply.answer, actions: reply.actions, sentAt: Date.now() },
    emotion: isEmotion(reply.emotion) ? reply.emotion : 'neutral',
  };
}

export function appendMessages(messages: ChatMessage[], ...added: ChatMessage[]): ChatMessage[] {
  return [...messages, ...added].slice(-VISIBLE_MESSAGES);
}

export function markFailed(messages: ChatMessage[], id: string, code: ErrorCode): ChatMessage[] {
  return messages.map((message) =>
    message.id === id ? { ...message, failed: code, unsure: message.unsure || !didNothing(code) } : message,
  );
}

/** A failed message as it is sent again: the same one, without the error. */
export function sentAgain({ failed: _failed, ...message }: ChatMessage): ChatMessage {
  return message;
}

/** Take a failed message out before it is sent again. */
export function withoutMessage(messages: ChatMessage[], id: string): ChatMessage[] {
  return messages.filter((message) => message.id !== id);
}
