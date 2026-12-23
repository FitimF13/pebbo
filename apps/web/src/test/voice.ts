import { vi } from 'vitest';
import type { Pebbo } from '../voice/usePebbo';

/** A conversation state for views, asleep unless something else is given. */
export function pebboWith(change: Partial<Omit<Pebbo, 'state'>> & { state?: Partial<Pebbo['state']> } = {}): Pebbo {
  const { state, ...rest } = change;
  return {
    status: 'idle',
    muted: false,
    level: 0,
    heard: '',
    says: '',
    start: vi.fn(async () => undefined),
    stop: vi.fn(),
    toggleMute: vi.fn(),
    ...rest,
    state: {
      connected: rest.status === 'connected',
      awake: false,
      userSpeaking: false,
      thinking: false,
      botSpeaking: false,
      emotionLingers: false,
      ...state,
    },
  };
}

class FakeTrack extends EventTarget {
  enabled = true;
  stopped = false;
  stop() {
    this.stopped = true;
  }
}

/** A peer connection that never touches a network. */
export class FakePeer {
  static last: FakePeer;
  readonly configuration: RTCConfiguration;
  readonly channel = { onopen: () => undefined, onmessage: (_: { data: string }) => undefined, send: vi.fn() };
  /** Whether each track was allowed to send when it was added. */
  readonly sending: boolean[] = [];
  connectionState = 'new';
  iceGatheringState = 'complete';
  localDescription = { sdp: 'offer' };
  onconnectionstatechange: () => void = () => undefined;

  constructor(configuration: RTCConfiguration) {
    this.configuration = configuration;
    FakePeer.last = this;
  }
  createDataChannel() {
    return this.channel;
  }
  addTrack(track: FakeTrack) {
    this.sending.push(track.enabled);
  }
  async createOffer() {
    return {};
  }
  async setLocalDescription() {}
  async setRemoteDescription() {}
  close() {}

  /** The core sends a message. */
  message(type: string, data: object = {}) {
    this.channel.onmessage({ data: JSON.stringify({ label: 'rtvi-ai', type, data }) });
  }
  breakOff() {
    this.connectionState = 'failed';
    this.onconnectionstatechange();
  }
}

/** A browser with a microphone and a core that accepts the call, unless told otherwise. */
export function mockVoice({ microphone, offer }: { microphone?: () => unknown; offer?: () => Response | Promise<Response> } = {}) {
  const track = new FakeTrack();
  const stream = { getTracks: () => [track], getAudioTracks: () => [track] };
  vi.stubGlobal('RTCPeerConnection', FakePeer);
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url !== '/api/offer') throw new Error(`Unexpected request to ${url}`);
      return offer ? offer() : Response.json({ sdp: 'answer', type: 'answer' });
    }),
  );
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: { getUserMedia: async () => microphone?.() ?? stream },
  });
  return track;
}
