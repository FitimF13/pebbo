import { afterEach, expect, test } from 'vitest';
import { focusClickedControls, rememberFocus } from './focus';

afterEach(() => document.body.replaceChildren());

test('a refresh nobody asked for does not bring the focus back to a control someone has just left', () => {
  const control = document.createElement('button');
  document.body.append(control);
  control.focus();
  const [afterRefresh, afterAction] = [rememberFocus(String, { onlyIfGone: true }), rememberFocus(String)];
  control.blur();
  afterRefresh();
  expect(document.activeElement).toBe(document.body);
  // After an action of theirs it returns, for example when the control was disabled meanwhile.
  afterAction();
  expect(document.activeElement).toBe(control);
});

test('a clicked control has the focus before anything handles the click, also in Safari', () => {
  focusClickedControls();
  document.body.innerHTML =
    '<form><input><button type="button"><svg></svg></button></form><label><input type="checkbox"> <b>On</b></label>';
  const [field, box] = document.querySelectorAll('input');
  const button = document.querySelector('button')!;
  const seen: (Element | null)[] = [];
  button.addEventListener('click', () => seen.push(document.activeElement));
  box!.addEventListener('change', () => seen.push(document.activeElement));
  const click = (selector: string, detail = 1) =>
    document.querySelector(selector)!.dispatchEvent(new MouseEvent('click', { bubbles: true, detail }));

  field!.focus();
  click('button', 0); // Enter in the field.
  click('svg');
  click('b');

  expect(seen).toEqual([field, button, box]);
});
