import { Button, FilledIconButton, FilledTonalButton, FilledTonalIconButton, Host, Icon, Text } from '@expo/ui/jetpack-compose';
import { fillMaxWidth, semantics } from '@expo/ui/jetpack-compose/modifiers';
import { TOUCH, useTheme } from '../theme';
import type { NativeButtonProps } from './nativeButton.types';
import { PLATFORM_ICONS } from './platformIcons';

/** A Material 3 button from Jetpack Compose. The system draws it, scales its text and tells TalkBack about it. */
export function NativeButton({ label, spoken = label, onPress, kind = 'primary', icon, disabled = false, wide = false }: NativeButtonProps) {
  const theme = useTheme();
  const colors = {
    primary: { containerColor: theme.accent, contentColor: theme.accentText },
    quiet: { containerColor: theme.soft, contentColor: theme.text },
    danger: { containerColor: theme.danger, contentColor: theme.dangerText },
  }[kind];
  const shared = { colors, enabled: !disabled, onClick: onPress };
  const IconButton = kind === 'primary' ? FilledIconButton : FilledTonalIconButton;
  const TextButton = kind === 'primary' ? Button : FilledTonalButton;
  return (
    <Host
      matchContents={wide ? { vertical: true } : true}
      colorScheme={theme.dark ? 'dark' : 'light'}
      style={wide ? { width: '100%' } : { minWidth: TOUCH, minHeight: TOUCH }}
    >
      {icon ? (
        <IconButton {...shared}>
          <Icon source={PLATFORM_ICONS[icon].android} size={22} contentDescription={spoken} />
        </IconButton>
      ) : (
        <TextButton {...shared} modifiers={[...(wide ? [fillMaxWidth()] : []), ...(spoken === label ? [] : [semantics({ contentDescription: spoken })])]}>
          <Text>{label}</Text>
        </TextButton>
      )}
    </Host>
  );
}
