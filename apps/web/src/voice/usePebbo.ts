import { useCallback, useEffect, useRef, useState } from 'react';
import type { PebboState } from '../face/expressions';
import { useMotion } from '../motion';
import { PebboConnection } from './connection';
import { problemOf, type VoiceProblem } from './problems';
import type { PebboEvent } from './rtvi';

export type ConnectionStatus = 'idle' | 'connecting' | 'connected' | 'error';

const EMOTION_LINGER_MS = 3000;
const MOUTH_TAIL_MS = 200;
const STILL_MOUTH_LEVEL = 0.4;
const QUIET_LEVEL = 0.05;
const SILENT_LEVELS = { body: 0, mouth: 0 };

/** Re-render only on visible changes, with silence always shown immediately. */
function visibleLevel(previous: number, measured: number): number {
  return measured === 0 || Math.abs(measured - previous) > 0.05 ? measured : previous;
}

/** Captions show what Pebbo says without markdown emphasis or emojis. */
export function cleanCaption(text: string): string {
  return text
    .replace(/\[\s*[a-zA-Z]{2,15}\s*\]/g, '')
    .replace(/\*+([^*]+)\*+/g, '$1')
    .replace(/\p{Extended_Pictographic}/gu, '')
    .replace(/\s{2,}/g, ' ');
}

export interface Pebbo {
  status: ConnectionStatus;
  problem?: VoiceProblem | undefined;
  state: PebboState;
  muted: boolean;
  level: number;
  /** Speech level. Undefined shows the expression's own mouth. */
  mouthLevel: number | undefined;
  heard: string;
  says: string;
  start(): Promise<void>;
  stop(): void;
  toggleMute(): void;
}

const initialState: PebboState = {
  connected: false,
  awake: false,
  userSpeaking: false,
  thinking: false,
  botSpeaking: false,
  emotionLingers: false,
};

/** Connects to the Pebbo core and keeps the conversation state for the face. */
export function usePebbo(): Pebbo {
  const [status, setStatus] = useState<ConnectionStatus>('idle');
  const [problem, setProblem] = useState<VoiceProblem>();
  const [state, setState] = useState<PebboState>(initialState);
  const [muted, setMuted] = useState(false);
  const [levels, setLevels] = useState(SILENT_LEVELS);
  // After speech stops, the number is the deadline for buffered audio to still move the mouth.
  const [mouthWindow, setMouthWindow] = useState<'speaking' | number>();
  const { reduced } = useMotion();
  const [heard, setHeard] = useState('');
  const [says, setSays] = useState('');
  const connection = useRef<PebboConnection | undefined>(undefined);
  const audio = useRef<HTMLAudioElement | undefined>(undefined);
  const meter = useRef<{ context: AudioContext; frame: number } | undefined>(undefined);
  const linger = useRef(0);
  const mutedRef = useRef(false);

  const handleEvent = useCallback((event: PebboEvent) => {
    switch (event.kind) {
      case 'user-speaking':
        setState((current) => ({ ...current, userSpeaking: event.speaking }));
        break;
      case 'thinking':
        setSays('');
        setState((current) => ({ ...current, thinking: true, emotion: undefined, emotionLingers: false }));
        break;
      case 'bot-speaking': {
        if (event.speaking) {
          setMouthWindow('speaking');
        } else {
          const deadline = performance.now() + MOUTH_TAIL_MS;
          setMouthWindow((current) => current === 'speaking' ? deadline : current);
        }
        window.clearTimeout(linger.current);
        setState((current) => ({ ...current, botSpeaking: event.speaking, thinking: false, emotionLingers: !event.speaking }));
        if (!event.speaking) {
          linger.current = window.setTimeout(
            () => setState((current) => ({ ...current, emotionLingers: false })),
            EMOTION_LINGER_MS,
          );
        }
        break;
      }
      case 'bot-interrupted':
        setMouthWindow(undefined);
        break;
      case 'emotion':
        setState((current) => ({ ...current, emotion: event.emotion }));
        break;
      case 'wake':
        if (!event.awake) setMouthWindow(undefined);
        // Nobody is waiting for an answer any more once the conversation is over.
        setState((current) => ({ ...current, awake: event.awake, thinking: event.awake && current.thinking }));
        break;
      case 'ignored':
        setState((current) => ({ ...current, thinking: false }));
        break;
      case 'heard':
        setHeard(event.text);
        break;
      case 'says':
        setSays((current) => `${current} ${cleanCaption(event.text)}`.trim());
        break;
      case 'ready':
        break;
    }
  }, []);

  useEffect(() => {
    if (typeof mouthWindow !== 'number') return;
    const timeout = window.setTimeout(
      () => setMouthWindow((current) => current === mouthWindow ? undefined : current),
      Math.max(0, mouthWindow - performance.now()),
    );
    return () => window.clearTimeout(timeout);
  }, [mouthWindow]);

  const stopMeter = useCallback(() => {
    if (!meter.current) return;
    cancelAnimationFrame(meter.current.frame);
    void meter.current.context.close();
    meter.current = undefined;
    setLevels(SILENT_LEVELS);
  }, []);

  const startMeter = useCallback(
    (stream: MediaStream) => {
      stopMeter();
      const context = new AudioContext();
      const analyser = context.createAnalyser();
      analyser.fftSize = 512;
      context.createMediaStreamSource(stream).connect(analyser);
      const samples = new Uint8Array(analyser.fftSize);
      let last = SILENT_LEVELS;
      const tick = () => {
        analyser.getByteTimeDomainData(samples);
        let sum = 0;
        for (const sample of samples) sum += ((sample - 128) / 128) ** 2;
        const measured = Math.min(1, Math.sqrt(sum / samples.length) * 5);
        const body = visibleLevel(last.body, measured);
        const mouth = visibleLevel(last.mouth, measured > QUIET_LEVEL ? measured : 0);
        if (body !== last.body || mouth !== last.mouth) {
          last = { body, mouth };
          setLevels(last);
        }
        if (meter.current) meter.current.frame = requestAnimationFrame(tick);
      };
      meter.current = { context, frame: requestAnimationFrame(tick) };
    },
    [stopMeter],
  );

  const mute = useCallback((next: boolean) => {
    mutedRef.current = next;
    connection.current?.setMuted(next);
    setMuted(next);
  }, []);

  const disconnect = useCallback(() => {
    connection.current?.disconnect();
    connection.current = undefined;
    window.clearTimeout(linger.current);
    stopMeter();
    if (audio.current) audio.current.srcObject = null;
    setState(initialState);
    setMouthWindow(undefined);
    setHeard('');
    setSays('');
  }, [stopMeter]);

  const stop = useCallback(() => {
    disconnect();
    setStatus('idle');
    setProblem(undefined);
    mute(false);
  }, [disconnect, mute]);

  /** Ends the conversation with a reason. A muted microphone stays muted when Pebbo wakes up again. */
  const fail = useCallback(
    (reason: VoiceProblem) => {
      disconnect();
      setStatus('error');
      setProblem(reason);
    },
    [disconnect],
  );

  const start = useCallback(async () => {
    setStatus('connecting');
    setProblem(undefined);
    const player = audio.current ?? new Audio();
    player.autoplay = true;
    audio.current = player;
    const next: PebboConnection = new PebboConnection({
      onEvent: handleEvent,
      onAudio: (stream) => {
        player.srcObject = stream;
        void player.play();
        startMeter(stream);
      },
      onClosed: () => {
        if (connection.current === next) fail('lost');
      },
      onMicrophoneLost: () => {
        if (connection.current === next) fail('microphone-missing');
      },
    });
    next.setMuted(mutedRef.current);
    connection.current = next;
    try {
      await next.connect();
      if (connection.current !== next) return;
      setState((current) => ({ ...current, connected: true }));
      setStatus('connected');
    } catch (cause) {
      next.disconnect();
      if (connection.current === next) fail(problemOf(cause));
    }
  }, [handleEvent, startMeter, fail]);

  const toggleMute = useCallback(() => mute(!mutedRef.current), [mute]);

  useEffect(() => () => {
    connection.current?.disconnect();
    stopMeter();
  }, [stopMeter]);

  const mouthActive = mouthWindow === 'speaking' || (mouthWindow !== undefined && !reduced);
  const mouthLevel = status === 'connected' && mouthActive ? (reduced ? STILL_MOUTH_LEVEL : levels.mouth) : undefined;
  return { status, problem, state, muted, level: levels.body, mouthLevel, heard, says, start, stop, toggleMute };
}
