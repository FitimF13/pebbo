import { useEffect, useState } from 'react';
import { Animated, Easing, StyleSheet } from 'react-native';
import Svg, { Defs, LinearGradient, Rect, Stop } from 'react-native-svg';
import { useReducedMotion } from '../accessibility';
import { useTheme } from '../theme';

/**
 * The glowing ring around Pebbo's base from the concept, as a thin line of light. It breathes while
 * Pebbo thinks. It only decorates: the state is also written next to the face.
 */
export function Ring({ active }: { active: boolean }) {
  const theme = useTheme();
  const reduced = useReducedMotion();
  const [glow] = useState(() => new Animated.Value(0.45));

  useEffect(() => {
    if (!active || reduced) {
      glow.setValue(active ? 1 : 0.45);
      return;
    }
    const step = (toValue: number) =>
      Animated.timing(glow, { toValue, duration: 900, easing: Easing.inOut(Easing.quad), useNativeDriver: true });
    const breathing = Animated.loop(Animated.sequence([step(1), step(0.35)]));
    breathing.start();
    return () => breathing.stop();
  }, [active, reduced, glow]);

  return (
    <Animated.View
      accessibilityElementsHidden
      importantForAccessibility="no-hide-descendants"
      style={[styles.ring, { opacity: glow }]}
    >
      <Svg width="100%" height={3}>
        <Defs>
          <LinearGradient id="ring" x1="0" y1="0" x2="1" y2="0">
            <Stop offset="0" stopColor={theme.glowStrong} stopOpacity={0} />
            <Stop offset="0.5" stopColor={theme.glowStrong} stopOpacity={1} />
            <Stop offset="1" stopColor={theme.glowStrong} stopOpacity={0} />
          </LinearGradient>
        </Defs>
        <Rect width="100%" height={3} rx={1.5} fill="url(#ring)" />
      </Svg>
    </Animated.View>
  );
}

const styles = StyleSheet.create({ ring: { height: 3, marginHorizontal: 20 } });
