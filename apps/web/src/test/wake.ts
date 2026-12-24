/**
 * Whether the core would wake up on a text, as `addresses_pebbo` in core/src/pebbo/voice/wake.py
 * decides it for one transcript. The words and limits are read from there, so only the steps are
 * written twice. The core also puts a transcript of up to three words before the next one, if that
 * follows within seconds: pass texts that follow each other as one to judge that.
 */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const source = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '../../../../core/src/pebbo/voice/wake.py'), 'utf8');

/** What stands behind `name =` in wake.py, up to the end of the value. */
function value(name: string): string {
  const found = new RegExp(`^${name} = (.*\\($[\\s\\S]*?^\\)|.*)$`, 'm').exec(source)?.[1];
  if (!found) throw new Error(`wake.py no longer has ${name}. Adapt test/wake.ts.`);
  return found;
}
const words = (name: string) => [...value(name).matchAll(/"([^"]*)"/g)].map((match) => match[1]!);

const NAME = words('NAME')[0]!;
const SPELLINGS = new Set(words('KNOWN_SPELLINGS'));
const GREETINGS = new Set(words('GREETINGS'));
const FUSED_GREETINGS = words('_FUSED_GREETINGS');
const SOUNDS = words('_PHONETIC');
const SIMILARITY = Number(value('_SIMILARITY'));
const SEARCH_WORDS = Number(value('_SEARCH_WORDS'));
const SPLIT_PART = Number(value('_SPLIT_PART'));

function phonetic(word: string): string {
  let sound = word;
  for (let index = 0; index < SOUNDS.length; index += 2) sound = sound.replaceAll(SOUNDS[index]!, SOUNDS[index + 1]!);
  return sound.replace(/(.)\1+/g, '$1');
}

/** The number of letters in common, counted like Python's `SequenceMatcher`. */
function common(a: string, b: string): number {
  let [size, atA, atB] = [0, 0, 0];
  for (let i = 0; i < a.length; i++) {
    for (let j = 0; j < b.length; j++) {
      let length = 0;
      while (i + length < a.length && a[i + length] === b[j + length]) length++;
      if (length > size) [size, atA, atB] = [length, i, j];
    }
  }
  if (size === 0) return 0;
  return common(a.slice(0, atA), b.slice(0, atB)) + size + common(a.slice(atA + size), b.slice(atB + size));
}

function isName(word: string): boolean {
  const [heard, name] = [phonetic(word), phonetic(NAME)];
  return SPELLINGS.has(word) || (2 * common(heard, name)) / (heard.length + name.length) >= SIMILARITY;
}

function nameLength(tokens: string[], index: number): number {
  const [token, next] = [tokens[index]!, tokens[index + 1]];
  if (GREETINGS.has(token)) return 0;
  if (isName(token)) return 1;
  return next && token.length <= SPLIT_PART && next.length <= SPLIT_PART && isName(token + next) ? 2 : 0;
}

export function wakesPebbo(text: string): boolean {
  const tokens = text.toLowerCase().match(/[a-zäöüß]+/g) ?? [];
  const [first = ''] = tokens;
  if (FUSED_GREETINGS.some((greeting) => first.startsWith(greeting) && first.length - greeting.length >= 3 && isName(first.slice(greeting.length)))) {
    return true;
  }
  for (let index = 0; index < Math.min(tokens.length, SEARCH_WORDS + 1); index++) {
    const length = nameLength(tokens, index);
    if (length) return tokens.slice(0, index).some((word) => GREETINGS.has(word)) || tokens.length - index - length >= 2;
  }
  return false;
}
