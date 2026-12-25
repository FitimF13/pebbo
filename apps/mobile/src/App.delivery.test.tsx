// @vitest-environment jsdom
/** How Pebbo reaches someone, in the settings: only what the core answered counts as set. */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { useEffect, useState } from 'react';
import { describe, expect, test, vi } from 'vitest';
import { announced, button, FakePebbo, later, openTab, setInBackground, settle, startApp, type } from './test/phone';
import type { SegmentedControlProps } from '@expo/ui/community/segmented-control';
import { de } from './i18n/de';
import { clockTime } from './screens/DeliverySection';

/** Like the picker on iOS: it keeps what was tapped until it is given another selection than before. */
vi.mock('@expo/ui/community/segmented-control', () => ({
  SegmentedControl({ values = [], selectedIndex, enabled = true, onChange }: SegmentedControlProps) {
    const [selected, setSelected] = useState(selectedIndex);
    useEffect(() => setSelected(selectedIndex), [selectedIndex]);
    return values.map((value, index) => (
      <button
        key={value}
        aria-pressed={index === selected}
        disabled={!enabled}
        onClick={() => {
          if (index === selected) return;
          setSelected(index);
          onChange?.({ nativeEvent: { selectedSegmentIndex: index, value } } as Parameters<typeof onChange>[0]);
        }}
      >
        {value}
      </button>
    ));
  },
}));

const texts = de.settings.delivery;
const toggle = (name: string) => screen.getByRole<HTMLInputElement>('switch', { name });

const selected = (value: string) => button(value).getAttribute('aria-pressed') === 'true';

async function openSettings(pebbo = new FakePebbo()) {
  const app = await startApp({ pebbo });
  openTab('Einstellungen');
  await screen.findByRole('switch', { name: texts.away });
  return app;
}

describe('delivery settings', () => {
  test('away, with and without an end', async () => {
    const { pebbo } = await openSettings();
    expect(toggle(texts.away).checked).toBe(false);
    fireEvent.click(toggle(texts.away));
    fireEvent.click(await screen.findByRole('button', { name: texts.awayFor }));
    expect(await screen.findByText(/^Schaltet sich selbst aus: (Heute|Morgen), /)).toBeDefined();
    fireEvent.click(toggle(texts.away));
    await waitFor(() => expect(toggle(texts.away).checked).toBe(false));
    expect(pebbo.changes).toEqual([{ away: true }, { away: true, minutes: 480 }, { away: false }]);
    expect(announced).toEqual([texts.saved, texts.saved, texts.saved]);
  });

  test('saying reminders out loud and the time until the phone gets them', async () => {
    const { pebbo } = await openSettings();
    fireEvent.click(toggle(texts.speak));
    await waitFor(() => expect(toggle(texts.speak).checked).toBe(false));
    fireEvent.click(screen.getByText('10 Min.'));
    await waitFor(() => expect(pebbo.changes).toEqual([{ speak: false }, { escalate_seconds: 600 }]));
  });

  test('quiet hours: own ones count only once they are saved', async () => {
    const { pebbo } = await openSettings();
    expect(screen.getByText(texts.quietNow('22:00', '07:00'))).toBeDefined();
    fireEvent.click(screen.getByText('Eigene'));
    type(texts.start, '21.30');
    type(texts.end, '25:00');
    fireEvent.click(button(texts.save));
    expect((await screen.findByRole('alert')).textContent).toBe(texts.timeWrong);
    expect(pebbo.changes).toEqual([]);
    type(texts.end, '6:45');
    fireEvent.click(button(texts.save));
    expect(await screen.findByText(texts.quietNow('21:30', '06:45'))).toBeDefined();
    expect(pebbo.changes).toEqual([{ quiet: { mode: 'own', start: '21:30', end: '06:45' } }]);
    fireEvent.click(screen.getByText('Keine'));
    await waitFor(() => expect(pebbo.changes).toHaveLength(2));
    expect(pebbo.changes[1]).toEqual({ quiet: { mode: 'off' } });
  });

  test('a change that got no answer shows what the core has', async () => {
    const { pebbo } = await openSettings();
    pebbo.offline = true;
    fireEvent.click(toggle(texts.away));
    expect(await screen.findByText(de.errors.offline)).toBeDefined();
    expect(toggle(texts.away).checked).toBe(false);
    pebbo.offline = false;
    fireEvent.click(button('Nochmals versuchen'));
    await waitFor(() => expect(screen.queryByText(de.errors.offline)).toBeNull());
  });

  test.each([
    ['away', () => toggle(texts.away), () => !toggle(texts.away).checked, { away: true }],
    ['saying out loud', () => toggle(texts.speak), () => toggle(texts.speak).checked, { speak: false }],
    ['the waiting time', () => button('10 Min.'), () => selected('3 Min.') && !selected('10 Min.'), { escalate_seconds: 600 }],
    ['no quiet hours', () => button('Keine'), () => selected('Haushalt') && !selected('Keine'), { quiet: { mode: 'off' } }],
  ] as const)('after an error %s is what the core has, and can be set again', async (_, control, asInCore, change) => {
    const { pebbo } = await openSettings();
    for (const connected of [true, false]) {
      pebbo.change = 'lost';
      pebbo.offline = !connected;
      fireEvent.click(control());
      expect(await screen.findByText(de.errors.offline)).toBeDefined();
      await waitFor(() => expect(asInCore()).toBe(true));
    }
    pebbo.change = 'answered';
    pebbo.offline = false;
    fireEvent.click(control());
    await waitFor(() => expect(pebbo.changes).toEqual([change]));
    await waitFor(() => expect(asInCore()).toBe(false));
  });

  test('after an error own quiet hours are not shown as set, and what was typed is still there', async () => {
    const { pebbo } = await openSettings();
    pebbo.change = 'lost';
    fireEvent.click(button('Eigene'));
    type(texts.start, '21:30');
    fireEvent.click(button(texts.save));
    expect(await screen.findByText(de.errors.offline)).toBeDefined();
    await waitFor(() => expect([selected('Haushalt'), selected('Eigene')]).toEqual([true, false]));
    pebbo.change = 'answered';
    fireEvent.click(button('Eigene'));
    fireEvent.click(button(texts.save));
    expect(await screen.findByText(texts.quietNow('21:30', '07:00'))).toBeDefined();
    expect(selected('Eigene')).toBe(true);
  });

  test('a change that was stored, but whose answer was lost, is shown as stored', async () => {
    const { pebbo } = await openSettings();
    pebbo.change = 'unanswered';
    fireEvent.click(toggle(texts.away));
    await waitFor(() => expect(toggle(texts.away).checked).toBe(true));
    fireEvent.click(button('Keine'));
    expect(await screen.findByText(texts.quietNone)).toBeDefined();
    expect(selected('Keine')).toBe(true);
    expect(screen.getByText(de.errors.offline)).toBeDefined();
    expect(announced).not.toContain(texts.saved);
  });

  test('coming back to the app asks for the state, away from the settings it does not', async () => {
    const { pebbo } = await openSettings();
    const questions = () => pebbo.calls.filter((call) => call === 'GET /delivery').length;
    const before = questions();
    pebbo.delivery = pebbo.delivery && { ...pebbo.delivery, settings: { ...pebbo.delivery.settings, away: true } };
    setInBackground(true);
    setInBackground(false);
    await waitFor(() => expect(toggle(texts.away).checked).toBe(true));
    openTab('Chat');
    setInBackground(true);
    setInBackground(false);
    await settle();
    expect(questions()).toBe(before + 1);
  });

  test('says where Pebbo thinks someone is as a sentence', async () => {
    const pebbo = new FakePebbo();
    pebbo.delivery = pebbo.delivery && { ...pebbo.delivery, presence: { place: 'unknown', signals: [] } };
    await openSettings(pebbo);
    expect(screen.getByText('Pebbo weiss gerade nicht, wo du bist.')).toBeDefined();
  });

  test('offline: the connection says it, and a try from here says it as well', async () => {
    const pebbo = new FakePebbo();
    pebbo.offline = true;
    await startApp({ pebbo });
    openTab('Einstellungen');
    expect(await screen.findByText(texts.lost)).toBeDefined();
    expect(screen.getAllByRole('alert').map((alert) => alert.textContent)).toEqual([de.errors.offline]);
    pebbo.offline = false;
    fireEvent.click(button('Nochmals versuchen'));
    expect(await screen.findByRole('switch', { name: texts.away })).toBeDefined();
  });

  test('an answer from before a change does not bring the earlier setting back', async () => {
    const pebbo = new FakePebbo();
    await openSettings(pebbo);
    const gate = later();
    pebbo.gate = gate.promise;
    openTab('Chat');
    openTab('Einstellungen');
    const before = pebbo.delivery;
    pebbo.gate = undefined;
    fireEvent.click(toggle(texts.away));
    await waitFor(() => expect(toggle(texts.away).checked).toBe(true));
    pebbo.delivery = before;
    await gate.arrive();
    await settle();
    expect(toggle(texts.away).checked).toBe(true);
  });
});

test('times as people type them', () => {
  expect(['7:00', '22.30', ' 06:45 ', '24:00', '7', '12:60', ''].map(clockTime)).toEqual([
    '07:00',
    '22:30',
    '06:45',
    undefined,
    undefined,
    undefined,
    undefined,
  ]);
});
