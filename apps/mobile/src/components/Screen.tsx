import type { ReactNode } from 'react';
import { Platform, type StyleProp, type ViewStyle } from 'react-native';
import { SafeAreaView } from 'react-native-screens/experimental';
import { usePebbos } from '../pebbos';
import { useSession } from '../session';
import { DemoBar, PebboBar } from './Bars';

interface Props {
  children: ReactNode;
  top?: boolean;
  /** Keep clear of the tab bar. Left out, a list does so itself where the platform lets it. */
  bottom?: boolean;
  style?: StyleProp<ViewStyle>;
}

/** The safe area every tab is built in. It carries the bar that says which Pebbo this is, or that it is the demo. */
export function Screen({ children, top = false, bottom, style }: Props) {
  const { demo } = useSession();
  const several = (usePebbos()?.names.length ?? 0) > 1;
  // iOS insets a list for the tab bar itself, on Android the screen has to. So does it for a bar,
  // which is no list.
  const edges = { top, bottom: bottom ?? (Platform.OS === 'android' || demo !== undefined || several) };
  return (
    <SafeAreaView edges={edges} style={style}>
      {children}
      {demo ? <DemoBar leave={demo.leave} /> : <PebboBar />}
    </SafeAreaView>
  );
}
