/**
 * What a request for approval would do and what became of it, in the app's language. The core sends
 * codes and names. A code this app does not know gets a general sentence, never a guess.
 */
import type { AppApproval, ApprovalTarget } from '@pebbo/contracts';
import type { Strings } from './i18n/de';

type Texts = Strings['approvals'];
type Verb = keyof Texts['verbs'];

/** Home Assistant's actions on [any device, a lock, a cover or valve], as `pebbo.tools.mcp` reads them. */
const VERBS: Record<string, [Verb, Verb, Verb]> = {
  hassturnon: ['on', 'lock', 'open'],
  hassturnoff: ['off', 'unlock', 'close'],
  hasstoggle: ['toggle', 'toggle', 'toggle'],
  hassopencover: ['open', 'open', 'open'],
  hassclosecover: ['close', 'close', 'close'],
  hassstopmoving: ['stop', 'stop', 'stop'],
  hasssetposition: ['position', 'position', 'position'],
  hasslightset: ['light', 'light', 'light'],
};

/**
 * What happens to one device. Any server can give a tool one of these names, but the core lists
 * devices only for actions it judged by them, so without a device there is no plain word.
 */
function verbOf(tool: string, { domain }: ApprovalTarget): Verb | undefined {
  const intent = /(?:^|_)(hass[a-z]+)$/i.exec(tool)?.[1]?.toLowerCase();
  const verbs = intent === undefined ? undefined : VERBS[intent];
  return verbs?.[domain === 'lock' ? 1 : domain === 'cover' || domain === 'valve' ? 2 : 0];
}

/** Whether nobody can tell what the request sets off: no device is named, or no plain word fits. */
export const isObscure = ({ tool, targets: [target] }: AppApproval) => !target || !verbOf(tool, target);

/** The whole request in a few words, as a title and in every sentence about it. */
export function actionOf({ tool, targets }: AppApproval, texts: Texts): string {
  const [target, ...others] = targets;
  const verb = target && verbOf(tool, target);
  if (!target || !verb) return texts.use(tool);
  return others.length > 0 ? texts.devices(targets.length) : texts.action(target.name, texts.verbs[verb]);
}

export interface Detail {
  label: string;
  value: string;
}

/** Every device the request reaches, with its room and what happens to it. None is left out. */
export function devicesOf({ tool, targets }: AppApproval, texts: Texts): Detail[] {
  return targets.map((target) => {
    const verb = verbOf(tool, target);
    return {
      label: verb ? texts.verbs[verb] : texts.device,
      value: target.area ? `${target.name} (${target.area})` : target.name,
    };
  });
}

/** The call as the core stored it, word for word. */
export function callOf({ tool, source, arguments: given }: AppApproval, texts: Texts): Detail[] {
  return [
    { label: texts.tool, value: tool },
    { label: texts.source, value: source.replace(/^mcp:/, '') },
    ...Object.entries(given ?? {}).map(([label, value]) => ({
      label,
      value: typeof value === 'string' ? value : JSON.stringify(value),
    })),
  ];
}

// These choose the devices, which are listed one by one.
const CHOOSES = new Set(['name', 'area', 'floor', 'domain', 'device_class']);

/** What the question before a decision lists: the devices with what is set on them, or else the call. */
export function inShort(approval: AppApproval, texts: Texts): Detail[] {
  const call = callOf(approval, texts);
  if (approval.targets.length === 0) return call;
  return [...devicesOf(approval, texts), ...call.slice(2).filter(({ label }) => !CHOOSES.has(label))];
}

const REASONS: Record<string, keyof Texts['reasons']> = {
  'guarded device': 'guarded',
  'unknown tool': 'unknown',
  'unknown source': 'unknown',
  'no overview': 'overview',
  rule: 'rule',
};

const has = <T extends object>(texts: T, code: string): code is Extract<keyof T, string> => Object.hasOwn(texts, code);

export function reasonOf({ reason }: AppApproval, texts: Texts): string | undefined {
  const known = Object.hasOwn(REASONS, reason) ? REASONS[reason] : undefined;
  return known && texts.reasons[known];
}

export function originOf({ origin }: AppApproval, texts: Texts): string | undefined {
  const kind = origin.split(':')[0] ?? '';
  return has(texts.origins, kind) ? texts.origins[kind] : undefined;
}

/** Where the request stands, or how it ended. */
export function stateOf({ status, outcome, origin, dispatch }: AppApproval, texts: Texts): string {
  if (status === 'failed') {
    if (outcome === 'restart') return texts.invalid.restart;
    if (dispatch === 'not_sent') return texts.states.notSent;
    return dispatch === 'rejected' ? texts.states.rejected : texts.states.failed;
  }
  if (status === 'invalid') {
    // Only a phone or a body has a pairing, and a spoken request with one came from a body.
    if (outcome === 'pairing' && origin === 'voice') return texts.invalid.body;
    return texts.invalid[has(texts.invalid, outcome) ? outcome : 'other'];
  }
  return texts.states[has(texts.states, status) ? status : 'other'];
}
