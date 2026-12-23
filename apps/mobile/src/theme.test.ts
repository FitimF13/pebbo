import { describe, expect, test, vi } from 'vitest';
import { dark, light, type Theme } from './theme';

vi.mock('react-native', () => ({}));

/** Relative luminance and contrast as WCAG 2.2 defines them. */
function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((at) => {
    const value = parseInt(hex.slice(at, at + 2), 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  }) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [low, high] = [luminance(a), luminance(b)].sort((x, y) => x - y) as [number, number];
  return (high + 0.05) / (low + 0.05);
}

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
