/** The voice routes of the synthetic Pebbo (`FakePebbo` in phone.tsx), as core/src/pebbo/voice_api.py answers. */
import { VOICE_TERMS, type VoiceView } from '@pebbo/contracts';

const REFUSED = { status: 409 };

export class FakeVoice {
  /** `undefined` is a core from before a phone could decide about a voice. */
  view: VoiceView | undefined = {
    status: 'off',
    samples: 0,
    agreed_at: null,
    agreed_via: null,
    paused_at: null,
    can_agree: true,
    asks_for: VOICE_TERMS,
  };
  /** What happens to a decision: stored, stored without an answer, or never arrived. */
  change: 'answered' | 'unanswered' | 'lost' = 'answered';
  /** Every decision that arrived. */
  decided: string[] = [];

  /** The core answers with a voice in another state. */
  set(view: Partial<VoiceView>): this {
    if (this.view) this.view = { ...this.view, ...view };
    return this;
  }

  answer(method: string, path: string, body: Record<string, string>): Response {
    if (!this.view) return Response.json({ detail: 'Not Found' }, { status: 404 });
    if (method === 'GET') return Response.json(this.view);
    if (this.change === 'lost') throw new TypeError('Network request failed');
    const what = method === 'DELETE' ? 'withdraw' : (path.split('/')[2] ?? '');
    this.decided.push(what);
    if (!this.decide(what, body)) return Response.json({ detail: 'Eine Meldung vom Core.' }, REFUSED);
    if (this.change === 'unanswered') throw new TypeError('Network request failed');
    return Response.json(this.view);
  }

  private decide(what: string, body: Record<string, string>): boolean {
    const { view } = this;
    if (!view) return false;
    if (what === 'withdraw') {
      this.set({ status: 'off', samples: 0, agreed_at: null, agreed_via: null, paused_at: null });
      return true;
    }
    if (what === 'agree') {
      if (!view.can_agree || body.agreed_to !== view.asks_for) return false;
      this.set({ status: 'on', agreed_at: Date.now() / 1000, agreed_via: 'phone', paused_at: null });
      return true;
    }
    if (view.agreed_at === null) return false;
    this.set(what === 'pause' ? { status: 'paused', paused_at: Date.now() / 1000 } : { status: 'on', paused_at: null });
    return true;
  }
}
