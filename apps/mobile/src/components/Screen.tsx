import type { ReactNode } from 'react';
import { Platform, type StyleProp, type ViewStyle } from 'react-native';
import { SafeAreaView } from 'react-native-screens/experimental';
import { useSession } from '../session';
import { DemoBar } from './DemoBar';

interface Props {
  children: ReactNode;
  top?: boolean;
  /** Keep clear of the tab bar. Left out, a list does so itself where the platform lets it. */
  bottom?: boolean;
  style?: StyleProp<ViewStyle>;
}

/** The safe area every tab is built in. In the demo it carries the bar that says so. */
export function Screen({ children, top = false, bottom, style }: Props) {
  const { demo } = useSession();
  // iOS insets a list for the tab bar itself, on Android the screen has to. So does it for the
  // demo's bar, which is no list.
  const edges = { top, bottom: bottom ?? (Platform.OS === 'android' || demo !== undefined) };
  return (
    <SafeAreaView edges={edges} style={style}>
      {children}
      {demo && <DemoBar leave={demo.leave} />}
    </SafeAreaView>
  );
}
