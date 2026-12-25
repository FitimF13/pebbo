import type { ImageSourcePropType } from 'react-native';
import type { NativeBottomTabIcon } from '@react-navigation/bottom-tabs/unstable';
import type { IconName } from './Icons';

export type ButtonKind = 'primary' | 'quiet' | 'danger';
export type ButtonIcon = Extract<IconName, 'send' | 'trash'>;

export interface NativeButtonProps {
  /** The text on the button. With an icon, only the screen reader says it. */
  label: string;
  /** What the screen reader says instead, where the text alone does not say what it is about. */
  spoken?: string;
  onPress(): void;
  kind?: ButtonKind;
  /** Show this icon instead of the label. */
  icon?: ButtonIcon;
  disabled?: boolean;
  /** Fill the width of the parent instead of fitting the label. */
  wide?: boolean;
}

/** The same icon for each platform's own controls: an SF Symbol on iOS, a tinted image on Android. */
export interface PlatformIcon {
  ios: Extract<NativeBottomTabIcon, { type: 'sfSymbol' }>['name'];
  android: ImageSourcePropType;
}
