import { describe, expect, test } from 'vitest';
import {
  AddressError,
  isPairingCode,
  isPublicPairingLink,
  localAddress,
  normalizeAddress,
  pairingLink,
  parsePairingLink,
} from './phone';

describe('pairing link', () => {
  test('round-trips the address and the code', () => {
    const link = pairingLink({ address: 'http://192.168.1.20:8100/', code: '042817' });
    expect(link).toBe('pebbo://pair?address=http%3A%2F%2F192.168.1.20%3A8100&code=042817');
    expect(parsePairingLink(link)).toEqual({ address: 'http://192.168.1.20:8100', code: '042817' });
  });

  test('carries the identity of the instance, and refuses a damaged one', () => {
    const target = { address: 'http://192.168.1.20:8100', code: '042817', identity: 'a1'.repeat(32) };
    const link = pairingLink(target);
    expect(parsePairingLink(link)).toEqual(target);
    expect(parsePairingLink(link.slice(0, -1))).toBeUndefined();
    expect(parsePairingLink(link.replace(/identity=.*/, 'identity='))).toBeUndefined();
  });

  test('rejects links that are not Pebbo pairings', () => {
    expect(parsePairingLink('https://example.org/pair?address=x&code=123456')).toBeUndefined();
    expect(parsePairingLink('pebbo://other?address=http://10.0.0.2:8100&code=123456')).toBeUndefined();
    expect(parsePairingLink('pebbo://pair?address=http://10.0.0.2:8100&code=12345')).toBeUndefined();
    expect(parsePairingLink('pebbo://pair?address=ftp://10.0.0.2&code=123456')).toBeUndefined();
    expect(parsePairingLink('kein link')).toBeUndefined();
    expect(parsePairingLink('pebbo://pair?address=http://pebbo.example.org&code=123456')).toBeUndefined();
  });

  test('tells a public address from a broken link', () => {
    expect(isPublicPairingLink('pebbo://pair?address=http://pebbo.example.org&code=123456')).toBe(true);
    expect(isPublicPairingLink('pebbo://pair?address=203.0.113.7&code=123456')).toBe(true);
    expect(isPublicPairingLink('pebbo://pair?address=http://10.0.0.2:8100&code=123456')).toBe(false);
    expect(isPublicPairingLink('pebbo://pair?address=http://pebbo.example.org&code=12345')).toBe(false);
    expect(isPublicPairingLink('pebbo://pair?address=ftp://10.0.0.2&code=123456')).toBe(false);
    expect(isPublicPairingLink('https://pebbo.example.org/pair?address=x&code=123456')).toBe(false);
  });
});

describe('localAddress', () => {
  test.each([
    ['127.0.0.1', 'http://127.0.0.1:8100'],
    ['localhost', 'http://localhost:8100'],
    ['[::1]', 'http://[::1]:8100'],
    ['10.0.2.2', 'http://10.0.2.2:8100'],
    ['172.16.0.5', 'http://172.16.0.5:8100'],
    ['172.31.255.5:9000', 'http://172.31.255.5:9000'],
    ['192.168.1.20', 'http://192.168.1.20:8100'],
    ['[fd12:3456::12]', 'http://[fd12:3456::12]:8100'],
    ['pebbo', 'http://pebbo:8100'],
    ['Pebbo.local', 'http://pebbo.local:8100'],
    ['pebbo.home.arpa', 'http://pebbo.home.arpa:8100'],
    ['https://pebbo.lan:8443/', 'https://pebbo.lan:8443'],
    ['https://192.168.1.20', 'https://192.168.1.20'],
  ])('accepts %s', (typed, address) => {
    expect(localAddress(typed)).toBe(address);
  });

  test.each([
    '203.0.113.7',
    'https://203.0.113.7',
    '172.32.0.1',
    '169.254.1.1',
    '100.64.0.1',
    '0.0.0.0',
    'pebbo.example.org',
    'https://pebbo.example.org',
    'http://192.168.1.20@pebbo.example.org',
    '192.168.1.20.example.org',
    'pebbo.local.example.org',
    '[2001:db8::1]',
    '[fe80::1]',
    '[::ffff:203.0.113.7]',
    '3405803783',
  ])('refuses %s', (typed) => {
    let problem: unknown;
    try {
      localAddress(typed);
    } catch (error) {
      problem = error;
    }
    expect(problem).toBeInstanceOf(AddressError);
    expect((problem as AddressError).problem).toBe('public');
  });
});

describe('normalizeAddress', () => {
  test('adds the scheme and the default port to a typed host', () => {
    expect(normalizeAddress(' 192.168.1.20 ')).toBe('http://192.168.1.20:8100');
    expect(normalizeAddress('pebbo.local:9000')).toBe('http://pebbo.local:9000');
    expect(normalizeAddress('http://pebbo.local:8100/')).toBe('http://pebbo.local:8100');
    expect(normalizeAddress('[fd00::12]')).toBe('http://[fd00::12]:8100');
  });

  test('refuses what is not an http address', () => {
    expect(() => normalizeAddress('')).toThrow(new AddressError('empty'));
    expect(() => normalizeAddress('ftp://pebbo.local')).toThrow(new AddressError('scheme'));
    expect(() => normalizeAddress('http://peb bo')).toThrow(new AddressError('invalid'));
  });

  test('checks pairing codes', () => {
    expect(isPairingCode('123456')).toBe(true);
    expect(isPairingCode('12345a')).toBe(false);
  });
});
