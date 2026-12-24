import { MicrophoneUnavailable, OfferRefused } from './problems';
import { clientReadyMessage, parseMessage, type PebboEvent } from './rtvi';

export interface ConnectionHandlers {
  onEvent(event: PebboEvent): void;
  onAudio(stream: MediaStream): void;
  /** An open conversation broke off. */
  onClosed(): void;
  /** The microphone was unplugged or its permission was taken back. */
  onMicrophoneLost(): void;
}

/** How long the core may take once the microphone is allowed. A busy computer needs a few seconds. */
export const CONNECT_TIMEOUT_MS = 15_000;

/**
 * A direct WebRTC connection between the browser and the Pebbo core on the local network.
 * No ICE servers are configured, so nothing is sent to public STUN or TURN servers.
 */
export class PebboConnection {
  private peer: RTCPeerConnection | undefined;
  private microphone: MediaStream | undefined;
  private muted = false;
  /** Ends an attempt that was cancelled, failed or took too long. */
  private readonly attempt = new AbortController();

  constructor(
    private readonly handlers: ConnectionHandlers,
    private readonly offerUrl = '/api/offer',
  ) {}

  /** Resolves once Pebbo can really be heard. Can only be called once. */
  async connect(): Promise<void> {
    if (!navigator.mediaDevices?.getUserMedia) throw new MicrophoneUnavailable();
    const microphone = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    this.microphone = microphone;
    const { signal } = this.attempt;
    if (signal.aborted) {
      // Cancelled while the browser was still asking. The microphone must not stay on.
      this.disconnect();
      throw signal.reason;
    }
    // Mute before the first sound leaves the page, for a conversation that resumes muted.
    this.setMuted(this.muted);
    for (const track of microphone.getAudioTracks()) {
      track.addEventListener('ended', () => this.handlers.onMicrophoneLost());
    }
    const timeout = window.setTimeout(() => this.attempt.abort(new Error('The core did not connect in time.')), CONNECT_TIMEOUT_MS);
    try {
      await Promise.race([this.call(microphone, signal), aborted(signal)]);
    } finally {
      window.clearTimeout(timeout);
    }
  }

  private async call(microphone: MediaStream, signal: AbortSignal): Promise<void> {
    const peer = new RTCPeerConnection({ iceServers: [] });
    this.peer = peer;
    for (const track of microphone.getAudioTracks()) peer.addTrack(track, microphone);

    const channel = peer.createDataChannel('pipecat');
    channel.onopen = () => channel.send(clientReadyMessage());
    channel.onmessage = (message: MessageEvent<string>) => {
      const event = parseMessage(message.data);
      if (event) this.handlers.onEvent(event);
    };
    peer.ontrack = (event) => {
      const [stream] = event.streams;
      this.handlers.onAudio(stream ?? new MediaStream([event.track]));
    };
    const connected = new Promise<void>((resolve) => {
      let open = false;
      peer.onconnectionstatechange = () => {
        if (peer.connectionState === 'connected') {
          open = true;
          resolve();
        } else if (['failed', 'closed', 'disconnected'].includes(peer.connectionState)) {
          if (open) this.handlers.onClosed();
          else this.attempt.abort(new Error('The connection to the core failed.'));
        }
      };
    });

    await peer.setLocalDescription(await peer.createOffer());
    await iceGatheringComplete(peer);
    const response = await fetch(this.offerUrl, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sdp: peer.localDescription?.sdp, type: 'offer' }),
      signal,
    });
    if (!response.ok) throw new OfferRefused(response.status);
    const answer = (await response.json()) as RTCSessionDescriptionInit;
    await peer.setRemoteDescription(answer);
    await connected;
  }

  setMuted(muted: boolean): void {
    this.muted = muted;
    for (const track of this.microphone?.getAudioTracks() ?? []) track.enabled = !muted;
  }

  /** Ends the conversation, or the attempt to start one. */
  disconnect(): void {
    this.attempt.abort(new Error('The connection was ended.'));
    for (const track of this.microphone?.getTracks() ?? []) track.stop();
    this.peer?.close();
    this.peer = undefined;
    this.microphone = undefined;
  }
}

function aborted(signal: AbortSignal): Promise<never> {
  return new Promise((_, reject) => signal.addEventListener('abort', () => reject(signal.reason as Error), { once: true }));
}

function iceGatheringComplete(peer: RTCPeerConnection): Promise<void> {
  if (peer.iceGatheringState === 'complete') return Promise.resolve();
  return new Promise((resolve) => {
    const timeout = window.setTimeout(resolve, 2000);
    peer.addEventListener('icegatheringstatechange', () => {
      if (peer.iceGatheringState === 'complete') {
        window.clearTimeout(timeout);
        resolve();
      }
    });
  });
}
