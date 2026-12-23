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
export function NativeButton({ label, onPress, kind = 'primary', icon, disabled = false, wide = false }: NativeButtonProps) {
  const theme = useTheme();
  // On the accent colour SwiftUI writes in white, which is hard to read on the light accent of dark mode.
  const text = kind === 'primary' && !disabled ? theme.accentText : undefined;
  return (
    <Host
      matchContents={wide ? { vertical: true } : true}
      colorScheme={theme.dark ? 'dark' : 'light'}
      ignoreSafeArea="all"
      style={wide ? { width: '100%' } : { minWidth: TOUCH, minHeight: TOUCH }}
    >
      <Button
        role={kind === 'danger' ? 'destructive' : 'default'}
        onPress={onPress}
        modifiers={[
          buttonStyle(kind === 'primary' ? 'borderedProminent' : 'bordered'),
          buttonBorderShape(icon ? 'circle' : 'capsule'),
          controlSize('large'),
          tint(kind === 'danger' ? theme.dangerText : theme.accent),
          disabledModifier(disabled),
          accessibilityLabel(label),
        ]}
      >
        {icon ? (
          <Image systemName={PLATFORM_ICONS[icon].ios} size={17} {...(text ? { color: text } : {})} />
        ) : (
          <Text modifiers={[...(wide ? [frame({ maxWidth: Infinity })] : []), ...(text ? [foregroundStyle(text)] : [])]}>
            {label}
          </Text>
        )}
      </Button>
    </Host>
  );
}
