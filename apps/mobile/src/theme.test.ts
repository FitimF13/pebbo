import { describe, expect, test, vi } from 'vitest';
import { contrast } from './test/contrast';
import { dark, light, type Theme } from './theme';

vi.mock('react-native', () => ({}));

const TEXT_ON: [keyof Theme, keyof Theme][] = [
  ['text', 'background'],
  ['text', 'card'],
  ['text', 'soft'],
  ['muted', 'background'],
  ['muted', 'card'],
  ['accent', 'background'],
  ['accent', 'card'],
  ['accentText', 'accent'],
  ['myBubbleText', 'myBubble'],
  ['dangerText', 'danger'],
  ['dangerText', 'background'],
  ['dangerText', 'card'],
  ['success', 'card'],
];

test('the contrast formula gives the known extremes', () => {
  expect(contrast('#ffffff', '#000000')).toBeCloseTo(21);
  expect(contrast('#777777', '#ffffff')).toBeCloseTo(4.48, 2);
});

describe.each([
  ['light', light],
  ['dark', dark],
])('%s', (_, theme) => {
  test.each(TEXT_ON)('%s is readable on %s', (text, surface) => {
    expect(contrast(theme[text] as string, theme[surface] as string)).toBeGreaterThanOrEqual(4.5);
  });
});
