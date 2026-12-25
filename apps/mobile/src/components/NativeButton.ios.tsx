import { Button, Host, Image, Text } from '@expo/ui/swift-ui';
import {
  accessibilityLabel,
  buttonBorderShape,
  buttonStyle,
  controlSize,
  disabled as disabledModifier,
  foregroundStyle,
  frame,
  tint,
} from '@expo/ui/swift-ui/modifiers';
import { TOUCH, useTheme } from '../theme';
import type { NativeButtonProps } from './nativeButton.types';
import { PLATFORM_ICONS } from './platformIcons';

/** A SwiftUI button. The system draws it, scales its text and tells VoiceOver about it. */
export function NativeButton({ label, spoken = label, onPress, kind = 'primary', icon, disabled = false, wide = false }: NativeButtonProps) {
  const theme = useTheme();
  // Always the filled style with both colours from the theme. SwiftUI's quieter styles write in the
  // tint on a pale layer of the same tint, which is hard to read. Disabled, the system picks the colours.
  const [background, text] = {
    primary: [theme.accent, theme.accentText],
    quiet: [theme.soft, theme.text],
    danger: [theme.danger, theme.dangerText],
  }[kind] as [string, string];
  return (
    <Host
      matchContents={wide ? { vertical: true } : true}
      colorScheme={theme.dark ? 'dark' : 'light'}
      ignoreSafeArea="all"
      style={wide ? { width: '100%' } : { minWidth: TOUCH, minHeight: TOUCH }}
    >
      <Button
        onPress={onPress}
        modifiers={[
          buttonStyle('borderedProminent'),
          buttonBorderShape(icon ? 'circle' : 'capsule'),
          controlSize('large'),
          tint(background),
          disabledModifier(disabled),
          accessibilityLabel(spoken),
        ]}
      >
        {icon ? (
          <Image systemName={PLATFORM_ICONS[icon].ios} size={17} {...(disabled ? {} : { color: text })} />
        ) : (
          <Text modifiers={[...(wide ? [frame({ maxWidth: Infinity })] : []), ...(disabled ? [] : [foregroundStyle(text)])]}>
            {label}
          </Text>
        )}
      </Button>
    </Host>
  );
}
