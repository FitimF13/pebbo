import { afterEach, expect, test } from 'vitest';
import { rememberFocus } from './focus';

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
