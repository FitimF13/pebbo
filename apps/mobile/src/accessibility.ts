/** What the phone's accessibility settings ask for. */
import { useEffect, useState } from 'react';
import { AccessibilityInfo, useWindowDimensions } from 'react-native';

/** Have the screen reader say something that changed without moving its focus. Silent without one. */
export function announce(text: string): void {
  AccessibilityInfo.announceForAccessibility(text);
}

/** Whether the person asked the phone for less movement. Follows the setting while the app is open. */
export function useReducedMotion(): boolean {
  // Still until the setting is known, so nothing moves that should not.
  const [reduced, setReduced] = useState(true);
  useEffect(() => {
    let current = true;
    AccessibilityInfo.isReduceMotionEnabled().then(
      (value) => current && setReduced(value),
      () => undefined,
    );
    const subscription = AccessibilityInfo.addEventListener('reduceMotionChanged', setReduced);
    return () => {
      current = false;
      subscription.remove();
    };
  }, []);
  return reduced;
}

/** Whether text is so large that labels and values need a line of their own. */
export function useLargeText(): boolean {
  return useWindowDimensions().fontScale >= 1.35;
}
