import { describe, expect, test, vi } from 'vitest';
import type { AppApproval } from '@pebbo/contracts';
import { actionOf, callOf, devicesOf, inShort, originOf, reasonOf, stateOf } from './approvalText';
import { de } from './i18n/de';
import { en } from './i18n/en';

vi.mock('react-native', () => ({}));

const device = (name: string, domain: string, area = '') => ({ name, domain, area, kind: '' });

const request = (changes: Partial<AppApproval>) =>
  ({ tool: 'zuhause_HassTurnOff', source: 'mcp:zuhause', arguments: {}, targets: [], outcome: '', ...changes }) as AppApproval;

const action = (tool: string, ...targets: AppApproval['targets']) => actionOf(request({ tool, targets }), de.approvals);

describe('what a request would do', () => {
  test.each([
    ['zuhause_HassTurnOff', 'lock', 'Haustür aufschliessen', 'Unlock: Haustür'],
    ['zuhause_HassTurnOn', 'lock', 'Haustür abschliessen', 'Lock: Haustür'],
    ['zuhause_HassTurnOn', 'cover', 'Haustür öffnen', 'Open: Haustür'],
    ['zuhause_HassTurnOff', 'valve', 'Haustür schliessen', 'Close: Haustür'],
    ['zuhause_HassTurnOff', 'alarm_control_panel', 'Haustür ausschalten', 'Switch off: Haustür'],
    ['zuhause_homeassistant__HassOpenCover', 'cover', 'Haustür öffnen', 'Open: Haustür'],
  ])('%s on a %s', (tool, domain, german, english) => {
    const targets = [device('Haustür', domain)];
    expect(action(tool, ...targets)).toBe(german);
    expect(actionOf(request({ tool, targets }), en.approvals)).toBe(english);
  });

  test('names every device of a call that reaches several, each with what happens to it', () => {
    const targets = [device('Flurlicht', 'light', 'Flur'), device('Haustür', 'lock', 'Flur')];
    expect(action('zuhause_HassTurnOff', ...targets)).toBe('2 Geräte auf einmal steuern');
    expect(devicesOf(request({ targets }), de.approvals)).toEqual([
      { label: 'ausschalten', value: 'Flurlicht (Flur)' },
      { label: 'aufschliessen', value: 'Haustür (Flur)' },
    ]);
  });

  test('gives no plain words to a tool the core did not judge by its devices, or that it does not know', () => {
    // Another server can offer a tool of the same name that does something else.
    expect(action('fremd_HassTurnOff')).toBe('«fremd_HassTurnOff» ausführen');
    expect(action('zuhause_HassNewThing', device('Haustür', 'lock'))).toBe('«zuhause_HassNewThing» ausführen');
    expect(action('constructor', device('Haustür', 'lock'))).toBe('«constructor» ausführen');
  });

  test('shows the call word for word', () => {
    const call = request({ tool: 'zuhause_script', arguments: { laut: true, raum: ['Flur', 'Bad'], text: 'Gute Nacht' } });
    expect(callOf(call, de.approvals).map(({ label, value }) => `${label}=${value}`)).toEqual([
      'Werkzeug=zuhause_script',
      'Kommt von=zuhause',
      'laut=true',
      'raum=["Flur","Bad"]',
      'text=Gute Nacht',
    ]);
    expect(callOf(request({ arguments: null }), de.approvals)).toHaveLength(2);
  });
});

test('the question before a decision names what is set on a device', () => {
  const targets = [device('Garagentor', 'cover', 'Garage')];
  const call = { tool: 'zuhause_HassSetPosition', targets, arguments: { name: 'Garagentor', position: 100 } };
  expect(inShort(request(call), de.approvals).map(({ label, value }) => `${label}: ${value}`)).toEqual([
    'verstellen: Garagentor (Garage)',
    'position: 100',
  ]);
  expect(inShort(request({ tool: 'x', arguments: { name: 'Gast' } }), de.approvals)).toHaveLength(3);
});

describe('what became of it', () => {
  test.each(['failed', 'invalid'] as const)('a restart may have restored a request that already ran (%s)', (status) => {
    const ended = request({ status, outcome: 'restart', dispatch: 'unknown' });
    expect(stateOf(ended, de.approvals)).toBe(de.approvals.invalid.restart);
    expect(stateOf(ended, de.approvals)).toMatch(/unklar/);
    expect(stateOf(ended, en.approvals)).toMatch(/unknown/);
  });

  test.each([
    ['no overview', /Geräte gerade nicht/],
    ['changed', /eine Regel, eine Rolle, ein Gerät/],
    ['approver', /Wer freigegeben hat, darf das nicht mehr/],
    ['pairing', /von dem die Anfrage kam/],
    ['routine', /Die Routine wurde seit der Anfrage geändert, pausiert oder gelöscht/],
    ['voice', /Eine Stimme, auf der die Anfrage beruhte, wurde in Pebbo gelöscht/],
    ['not approvable', /lässt sich nicht im Voraus freigeben/],
    ['', /hat sich etwas geändert/],
    ['a reason of a later version', /hat sich etwas geändert/],
    ['toString', /hat sich etwas geändert/],
  ])('invalid because of "%s"', (outcome, text) => {
    expect(stateOf(request({ status: 'invalid', outcome }), de.approvals)).toMatch(text);
    expect(stateOf(request({ status: 'invalid', outcome }), de.approvals)).toMatch(/Es ist nichts passiert/);
  });

  test('the end of a routine does not promise that the step asks again', () => {
    expect(de.approvals.invalid.routine).toMatch(/passiert\. Läuft sie später wieder, hängt es von ihrer Freigabe ab, ob der Schritt erneut fragt\.$/);
    expect(en.approvals.invalid.routine).toMatch(/happened\. If it runs again later, its approval decides whether the step asks again\.$/);
  });

  test('a request from a body that was removed does not speak of a phone', () => {
    const ended = request({ status: 'invalid', outcome: 'pairing', origin: 'voice' });
    expect(stateOf(ended, de.approvals)).toBe(de.approvals.invalid.body);
    expect(stateOf(ended, en.approvals)).toMatch(/body the request came from is no longer paired\. Nothing happened/);
    expect(stateOf({ ...ended, origin: 'phone:3' }, de.approvals)).toBe(de.approvals.invalid.pairing);
  });

  test('a status, a reason or an origin of a later version gets no wrong sentence', () => {
    const later = request({ status: 'handed on' as never, reason: 'new', origin: 'watch:3' });
    expect(stateOf(later, de.approvals)).toBe('Nicht mehr offen.');
    expect(reasonOf(later, de.approvals)).toBeUndefined();
    expect(originOf(later, de.approvals)).toBeUndefined();
    expect(originOf(request({ origin: 'routine:4' }), en.approvals)).toBe('Routine');
  });

  test('a call that failed is not called undone', () => {
    expect(stateOf(request({ status: 'failed', outcome: 'interrupted' }), en.approvals)).toMatch(/Check whether it happened/);
  });
});
