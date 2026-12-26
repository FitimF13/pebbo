import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, test } from 'vitest';

const here = dirname(fileURLToPath(import.meta.url));
const read = (name: string) => readFileSync(join(here, name), 'utf8');

type Scheme = 'light' | 'dark';

/** The plain colours of tokens.css, one value per scheme. */
const tokens = new Map<string, Record<Scheme, string>>();
for (const [, name, light, dark, both] of read('tokens.css').matchAll(
  /--([\w-]+): (?:light-dark\((#[\da-f]{6}), (#[\da-f]{6})\)|(#[\da-f]{6}));/g,
)) {
  tokens.set(name!, { light: light ?? both!, dark: dark ?? both! });
}

/** WCAG 2.2 relative luminance and contrast. */
function luminance(hex: string): number {
  const [red, green, blue] = [1, 3, 5].map((start) => {
    const value = Number.parseInt(hex.slice(start, start + 2), 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  }) as [number, number, number];
  return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
}

function contrast(first: string, second: string, scheme: Scheme): number {
  const [lighter, darker] = [first, second].map((name) => luminance(tokens.get(name)![scheme])).sort((a, b) => b - a);
  return (lighter! + 0.05) / (darker! + 0.05);
}

const TEXT_ON: Record<string, string[]> = {
  page: ['text', 'text-muted', 'accent', 'danger', 'notice'],
  surface: ['text', 'text-muted', 'accent', 'danger', 'success', 'notice'],
  'surface-sunk': ['text', 'text-muted', 'accent', 'danger', 'notice'],
  'accent-soft': ['text'],
  accent: ['on-accent'],
  'danger-soft': ['danger'],
  'success-soft': ['success'],
  'notice-soft': ['text', 'notice'],
  wall: ['text', 'text-muted'],
  'wall-high': ['text', 'text-muted'],
  desk: ['text', 'text-muted'],
  'desk-near': ['text', 'text-muted', 'accent'],
  screen: ['screen-text', 'screen-muted', 'glow'],
  'screen-raised': ['screen-text', 'screen-muted'],
};

describe.each(['light', 'dark'] as const)('colours in the %s scheme', (scheme) => {
  test.each(Object.entries(TEXT_ON).flatMap(([background, all]) => all.map((text) => [text, background] as const)))(
    '%s is readable on %s',
    (text, background) => {
      expect(contrast(text, background, scheme)).toBeGreaterThanOrEqual(4.5);
    },
  );

  test('the outline of fields stands out', () => {
    for (const background of ['page', 'surface', 'surface-sunk']) {
      expect(contrast('field-line', background, scheme), background).toBeGreaterThanOrEqual(3);
    }
  });
});

const sheets = readdirSync(here).filter((name) => name.endsWith('.css'));

test('no style sheet loads anything from elsewhere', () => {
  expect(sheets.length).toBeGreaterThan(0);
  for (const name of sheets) expect(read(name), name).not.toMatch(/@import|@font-face|url\(/);
});

test('reduced motion stops every animation and transition', () => {
  expect(read('base.css')).toMatch(/\[data-motion='reduced'\][^{]*\{[^}]*animation:[^;]*none[^}]*transition:[^;]*none/);
});

test('nothing in the control centre asks for more width than a narrow window with large text has', () => {
  const css = read('control.css');
  // Inherited by everything in it. The layout itself is measured by tools/layout-check.mjs.
  expect(css).toMatch(/\n\.control,\n\.tray,\n\.dialog \{[^}]*overflow-wrap: anywhere/);
  // Text at 200 % leaves less than 10rem of 320 px.
  const demands = [...css.matchAll(/(?:minmax\(|min-width: )([\d.]+)rem/g)].filter(([, size]) => Number(size) > 9);
  expect(demands.map(([demand]) => demand)).toEqual([]);
});

test('the face view keeps long words in the window and cannot be scrolled sideways', () => {
  const css = read('stage.css');
  expect(css).toMatch(/^\.stage \{[^}]*overflow: clip;[^}]*overflow-wrap: anywhere;/m);
  expect(css).toMatch(/\n\.console \{[^}]*grid-template-columns: minmax\(0, 1fr\)/);
});

test('an error of an action stays in view, wherever its button is', () => {
  const css = read('control.css');
  expect(css).toMatch(/\n\.tray \{[^}]*position: fixed/);
  // Several errors and a notice stand one above the other. None has a place of its own on top of that.
  expect(css).toMatch(/\n\.tray \{[^}]*flex-direction: column/);
  expect(css).toMatch(/\n\.tray-errors \{[^}]*display: grid/);
  expect(css).not.toMatch(/\.(notice|message[\w-]*)[^{}]*\{[^}]*position:/);
});
