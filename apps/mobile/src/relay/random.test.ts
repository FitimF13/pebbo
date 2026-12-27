import { randomUUID } from 'node:crypto';
import { expect, test, vi } from 'vitest';
import { hex } from './bytes';
import { randomFrom } from './random';

vi.mock('expo', () => ({ uuid: {} }));

test('every byte comes from the identifiers of the phone, and none is used twice', () => {
  const identifiers: string[] = [];
  const random = randomFrom(() => {
    const identifier = randomUUID();
    identifiers.push(identifier);
    return identifier;
  });
  const drawn = [random(32), random(48), random(1)];
  expect(drawn.map((bytes) => bytes.length)).toEqual([32, 48, 1]);
  // An identifier has 122 random bits, so 32 bytes need at least three of them.
  expect(identifiers).toHaveLength(3 + 6 + 3);
  expect(hex(drawn[1]!.slice(0, 32))).not.toBe(hex(drawn[0]!));
  // Known bytes for known identifiers, so nothing else goes in.
  const again = randomFrom(() => identifiers.shift()!);
  expect([again(32), again(48), again(1)]).toEqual(drawn);
});

test('without the phone or with a source that repeats itself there is no random number, and never a weaker one', () => {
  const weak = vi.spyOn(Math, 'random');
  expect(() => randomFrom(() => { throw new Error('no native part'); })(32)).toThrow();
  expect(() => randomFrom(() => 'a5a5a5a5-a5a5-45a5-85a5-a5a5a5a5a5a5')(32)).toThrow();
  expect(() => randomFrom(() => '')(32)).toThrow();
  expect(() => randomFrom(() => undefined as never)(32)).toThrow();
  expect(weak).not.toHaveBeenCalled();
});
