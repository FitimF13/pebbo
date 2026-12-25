// @vitest-environment jsdom
/**
 * What the app hands to SwiftUI and Jetpack Compose. Stand-ins take the place of the native views, so
 * this shows labels, roles and colours, not how a phone draws them.
 */
import { cleanup, render } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { contrast } from '../test/contrast';
import { light } from '../theme';
import { NativeButton as AndroidButton } from './NativeButton.android';
import { NativeButton as IosButton } from './NativeButton.ios';

type Props = Record<string, unknown> & { children?: ReactNode };

const views = vi.hoisted(() => ({ seen: [] as [string, Record<string, unknown>][] }));
const { view, modifier } = vi.hoisted(() => ({
  view: (name: string) => (props: Record<string, unknown> & { children?: unknown }) => {
    views.seen.push([name, props]);
    return props.children as never;
  },
  modifier: (name: string) => (value: unknown) => [name, value],
}));

vi.mock('@expo/ui/swift-ui', () => ({
  Host: view('Host'),
  Button: view('Button'),
  Image: view('Image'),
  Text: view('Text'),
}));
vi.mock('@expo/ui/swift-ui/modifiers', () => ({
  accessibilityLabel: modifier('accessibilityLabel'),
  buttonBorderShape: modifier('buttonBorderShape'),
  buttonStyle: modifier('buttonStyle'),
  controlSize: modifier('controlSize'),
  disabled: modifier('disabled'),
  foregroundStyle: modifier('foregroundStyle'),
  frame: modifier('frame'),
  tint: modifier('tint'),
}));
vi.mock('@expo/ui/jetpack-compose', () => ({
  Host: view('Host'),
  Button: view('Button'),
  FilledTonalButton: view('FilledTonalButton'),
  FilledIconButton: view('FilledIconButton'),
  FilledTonalIconButton: view('FilledTonalIconButton'),
  Icon: view('Icon'),
  Text: view('Text'),
}));
vi.mock('@expo/ui/jetpack-compose/modifiers', () => ({
  fillMaxWidth: () => ['fillMaxWidth', undefined],
  semantics: modifier('semantics'),
}));

const props = (name: string): Props => {
  const found = views.seen.find(([seen]) => seen === name);
  if (!found) throw new Error(`Nothing drew a ${name}.`);
  return found[1];
};
const modifiers = (name: string) => Object.fromEntries(props(name).modifiers as [string, unknown][]);

beforeEach(() => void (views.seen.length = 0));
afterEach(cleanup);

describe('iOS', () => {
  test('a labelled button', () => {
    const onPress = vi.fn();
    render(<IosButton label="Koppeln" onPress={onPress} wide />);
    expect(modifiers('Button')).toMatchObject({
      accessibilityLabel: 'Koppeln',
      buttonStyle: 'borderedProminent',
      disabled: false,
      tint: light.accent,
    });
    expect(props('Text').children).toBe('Koppeln');
    expect(modifiers('Text')).toMatchObject({ foregroundStyle: light.accentText });
    (props('Button').onPress as () => void)();
    expect(onPress).toHaveBeenCalledOnce();
  });

  test('an icon keeps its label for VoiceOver', () => {
    render(<IosButton label="Löschen: Mag Tee" icon="trash" kind="danger" onPress={() => undefined} disabled />);
    expect(modifiers('Button')).toMatchObject({ accessibilityLabel: 'Löschen: Mag Tee', disabled: true });
    expect(props('Image').systemName).toBe('trash');
  });

  // The filled style takes exactly these two colours, the bordered one would mix its own.
  test.each(['primary', 'quiet', 'danger'] as const)('a %s button is readable', (kind) => {
    render(<IosButton label="Nochmals senden" kind={kind} onPress={() => undefined} />);
    expect(modifiers('Button').buttonStyle).toBe('borderedProminent');
    const [background, text] = [modifiers('Button').tint, modifiers('Text').foregroundStyle] as [string, string];
    expect(contrast(text, background)).toBeGreaterThanOrEqual(4.5);
  });
});

describe('Android', () => {
  test('a labelled button', () => {
    const onPress = vi.fn();
    render(<AndroidButton label="Koppeln" onPress={onPress} wide />);
    expect(props('Button')).toMatchObject({
      enabled: true,
      colors: { containerColor: light.accent, contentColor: light.accentText },
    });
    expect(props('Text').children).toBe('Koppeln');
    (props('Button').onClick as () => void)();
    expect(onPress).toHaveBeenCalledOnce();
  });

  test('an icon keeps its label for TalkBack', () => {
    render(<AndroidButton label="Löschen: Mag Tee" icon="trash" kind="danger" onPress={() => undefined} disabled />);
    expect(props('FilledTonalIconButton')).toMatchObject({ enabled: false, colors: { contentColor: light.dangerText } });
    expect(props('Icon').contentDescription).toBe('Löschen: Mag Tee');
  });
});

test('a button can say more to a screen reader than it shows', () => {
  const button = { label: 'Freigeben', spoken: 'Freigeben: Haustür aufschliessen', onPress: () => undefined };
  render(<IosButton {...button} />);
  expect(modifiers('Button')).toMatchObject({ accessibilityLabel: button.spoken });
  expect(props('Text').children).toBe('Freigeben');
  views.seen.length = 0;
  render(<AndroidButton {...button} />);
  expect(modifiers('Button')).toEqual({ semantics: { contentDescription: button.spoken } });
  expect(props('Text').children).toBe('Freigeben');
});
