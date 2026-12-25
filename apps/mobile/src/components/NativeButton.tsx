import { StyleSheet, Text, View } from 'react-native';
import { radius, TOUCH, useTheme } from '../theme';
import { Icon } from './Icons';
import type { NativeButtonProps } from './nativeButton.types';

/**
 * Stand-in for the platforms' own buttons where there are none: the screen tests. Phones use
 * NativeButton.ios.tsx (SwiftUI) and NativeButton.android.tsx (Jetpack Compose).
 *
 * Not a `Pressable`: react-native-web passes it `disabled` and `onPress` in an effect after the
 * render. Until that ran, a button that already looks free would still ignore a tap.
 */
export function NativeButton({ label, spoken = label, onPress, kind = 'primary', icon, disabled = false, wide = false }: NativeButtonProps) {
  const theme = useTheme();
  const [background, color] = {
    primary: [theme.accent, theme.accentText],
    quiet: [theme.soft, theme.text],
    danger: [theme.danger, theme.dangerText],
  }[kind] as [string, string];
  return (
    <View
      role="button"
      aria-label={spoken}
      aria-disabled={disabled}
      onClick={disabled ? undefined : () => onPress()}
      style={[
        styles.button,
        icon ? styles.icon : styles.text,
        { backgroundColor: background, opacity: disabled ? 0.5 : 1, alignSelf: wide ? 'stretch' : 'auto' },
      ]}
    >
      {icon ? <Icon name={icon} color={color} size={20} /> : <Text style={[styles.label, { color }]}>{label}</Text>}
    </View>
  );
}

const styles = StyleSheet.create({
  button: { minHeight: TOUCH, alignItems: 'center', justifyContent: 'center', borderRadius: radius.pill },
  text: { paddingHorizontal: 20, paddingVertical: 10 },
  icon: { width: TOUCH },
  label: { fontSize: 16, fontWeight: '600', textAlign: 'center' },
});
