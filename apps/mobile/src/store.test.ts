/** The store listing in docs/store.md: within the stores' limits, and in step with app.json. */
import { readFileSync } from 'node:fs';
import { describe, expect, test } from 'vitest';
import app from '../app.json';
import german from '../locales/de.json';
import english from '../locales/en.json';

const page = readFileSync(new URL('../../../docs/store.md', import.meta.url), 'utf8').replaceAll('\r\n', '\n');
const listing = page.slice(page.indexOf('## Listing texts'), page.indexOf('## Notes for the review'));

const fields = [...listing.matchAll(/^### (.+), at most (\d+)\n([\s\S]*?)(?=^### |(?![\s\S]))/gm)].map(
  ([, name = '', limit, body = '']) => ({
    name,
    limit: Number(limit),
    texts: [...body.matchAll(/^(German|English):\n\n```text\n([\s\S]*?)\n```$/gm)].map(([, language, text = '']) => ({
      language,
      text,
    })),
  }),
);

test('the listing has every field in both languages', () => {
  expect(fields.map(({ name, limit }) => [name, limit])).toEqual([
    ['Name', 30],
    ['Subtitle', 30],
    ['Short description', 80],
    ['Description', 4000],
    ['Keywords', 100],
  ]);
  for (const { texts } of fields) expect(texts.map(({ language }) => language)).toEqual(['German', 'English']);
});

describe.each(fields)('$name', ({ name, limit, texts }) => {
  test.each(texts)('fits in $language', ({ text }) => {
    const length = name === 'Keywords' ? new TextEncoder().encode(text).length : text.length;
    expect(text.trim()).not.toBe('');
    expect(length).toBeLessThanOrEqual(limit);
  });
});

test('the page quotes the question for the local network as the app asks it', () => {
  const { ios } = app.expo;
  expect(english.ios.NSLocalNetworkUsageDescription).toBe(ios.infoPlist.NSLocalNetworkUsageDescription);
  for (const { ios: texts } of [german, english]) expect(page).toContain(`"${texts.NSLocalNetworkUsageDescription}"`);
  // No other question. Every one of them needs a text that ends like this.
  expect(Object.keys(ios.infoPlist).filter((key) => key.endsWith('UsageDescription'))).toEqual(['NSLocalNetworkUsageDescription']);
});

test('permissions the app does not use are switched off, and the page lists each of them', () => {
  expect(app.expo.plugins).toContainEqual(['expo-secure-store', { faceIDPermission: false }]);
  const blocked = [
    'READ_EXTERNAL_STORAGE',
    'SYSTEM_ALERT_WINDOW',
    'USE_BIOMETRIC',
    'USE_FINGERPRINT',
    'WRITE_EXTERNAL_STORAGE',
  ];
  expect(app.expo.android.blockedPermissions).toEqual(blocked.map((name) => `android.permission.${name}`));
  const table = page.slice(page.indexOf('### Switched off'), page.indexOf('## Privacy and data use'));
  const listed = [...table.matchAll(/^\| Android \| (.+?) \|/gm)].flatMap(([, cell = '']) => cell.match(/[A-Z_]{4,}/g) ?? []);
  expect(listed.sort()).toEqual(blocked);
});
