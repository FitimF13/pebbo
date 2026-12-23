/** The chat on the phone: messages as shown, built from the core's replies. */
import { isEmotion, type ChatResponse, type Emotion } from '@pebbo/contracts';
import type { ErrorCode } from './errors';

export interface ChatMessage {
  id: string;
  from: 'me' | 'pebbo';
  text: string;
  /** What Pebbo did, shown as small confirmations under its answer. */
  actions: string[];
  /** Why Pebbo did not answer this message. */
  failed?: ErrorCode;
}

/** Only the last messages stay on screen. The core keeps its own short history per phone. */
export const VISIBLE_MESSAGES = 50;

let counter = 0;
const nextId = () => `${Date.now().toString(36)}-${(counter += 1)}`;

export function myMessage(text: string): ChatMessage {
  return { id: nextId(), from: 'me', text: text.trim(), actions: [] };
}

/** Pebbo's answer as a message, and the feeling its face shows with it. */
export function pebboMessage(reply: ChatResponse): { message: ChatMessage; emotion: Emotion } {
  return {
    message: { id: nextId(), from: 'pebbo', text: reply.answer, actions: reply.actions },
    emotion: isEmotion(reply.emotion) ? reply.emotion : 'neutral',
  };
}

export function appendMessages(messages: ChatMessage[], ...added: ChatMessage[]): ChatMessage[] {
  return [...messages, ...added].slice(-VISIBLE_MESSAGES);
}

export function markFailed(messages: ChatMessage[], id: string, code: ErrorCode): ChatMessage[] {
  return messages.map((message) => (message.id === id ? { ...message, failed: code } : message));
}

/** Take a failed message out before it is sent again. */
export function withoutMessage(messages: ChatMessage[], id: string): ChatMessage[] {
  return messages.filter((message) => message.id !== id);
}
