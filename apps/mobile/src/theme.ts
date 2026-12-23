/**
 * Pebbo's palette from the concept: cream, lavender and a warm glow, in light and dark. Every text
 * colour has a contrast of at least 4.5 to 1 on the surfaces it is used on (see theme.test.ts).
 */
import { useColorScheme } from 'react-native';

export interface Theme {
  dark: boolean;
  background: string;
  card: string;
  cardBorder: string;
  text: string;
  muted: string;
  accent: string;
  accentText: string;
  /** A light touch of the accent, for quiet buttons and small confirmations. */
  soft: string;
  myBubble: string;
  myBubbleText: string;
  glow: string;
  glowStrong: string;
  screen: string;
  danger: string;
  dangerText: string;
  success: string;
}

export const light: Theme = {
  dark: false,
  background: '#f4ebe1',
  card: '#fffaf4',
  cardBorder: '#e6d8c8',
  text: '#3b3142',
  muted: '#6b5f76',
  accent: '#6f5d88',
  accentText: '#ffffff',
  soft: '#f0e6f7',
  myBubble: '#735f8f',
  myBubbleText: '#ffffff',
  glow: '#ffd9a8',
  glowStrong: '#ffb36b',
  screen: '#17131c',
  danger: '#ffe4e4',
  dangerText: '#8a2c2c',
  success: '#1b6b43',
};

export const dark: Theme = {
  dark: true,
  background: '#121016',
  card: '#1f1a26',
  cardBorder: '#2e2737',
  text: '#f4ebe1',
  muted: '#a99bb5',
  accent: '#b9a6d3',
  accentText: '#17131c',
  soft: '#2a2333',
  myBubble: '#6f5d88',
  myBubbleText: '#ffffff',
  glow: '#ffd9a8',
  glowStrong: '#ffb36b',
  screen: '#0b090e',
  danger: '#3a1f24',
  dangerText: '#ffb4b4',
  success: '#6fd7a3',
};

export function useTheme(): Theme {
  return useColorScheme() === 'dark' ? dark : light;
}

export const radius = { card: 20, field: 14, bubble: 20, pill: 999 };

/** Content in the middle of a wide screen, so lines stay short on a tablet. */
export const column = { width: '100%', maxWidth: 600, alignSelf: 'center' } as const;

/** The smallest size of anything to tap, as both platforms recommend. */
export const TOUCH = 48;
