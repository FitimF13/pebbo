import Svg, { Circle, Path } from 'react-native-svg';

export type IconName = 'chat' | 'bell' | 'approval' | 'memory' | 'settings' | 'send' | 'check' | 'trash' | 'offline';

export const ICON_PATHS: Record<IconName, string[]> = {
  chat: ['M6 4.5h12a2.5 2.5 0 0 1 2.5 2.5v7a2.5 2.5 0 0 1-2.5 2.5h-6.5L7 20v-3.5H6A2.5 2.5 0 0 1 3.5 14V7A2.5 2.5 0 0 1 6 4.5z'],
  bell: ['M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 2h-15z', 'M10 21.5h4'],
  approval: ['M12 3.5l7 2.5v5c0 4.5-3 7.8-7 9.5-4-1.7-7-5-7-9.5V6z', 'M9 12l2.2 2.2L15.2 10'],
  memory: ['M7.5 3.5h9A1.5 1.5 0 0 1 18 5v15.5l-6-4.5-6 4.5V5a1.5 1.5 0 0 1 1.5-1.5z'],
  settings: ['M4 7h9.5', 'M18.5 7H20', 'M4 17h1.5', 'M10.5 17H20'],
  send: ['M12 19V5.5', 'M5.5 12L12 5.5l6.5 6.5'],
  check: ['M5 12.5l4.5 4.5L19 7.5'],
  trash: ['M5 7h14', 'M10 7V4.5h4V7', 'M7 7l1 13h8l1-13'],
  offline: ['M4 9.5a12 12 0 0 1 16 0', 'M7.5 13.5a7 7 0 0 1 9 0', 'M12 18h.01', 'M4.5 4.5l15 15'],
};

/**
 * Simple line icons, drawn locally. The PNGs in assets/icons, which Android's native controls need,
 * are drawn from the same paths. iOS uses SF Symbols there.
 */
export function Icon({ name, color, size = 24 }: { name: IconName; color: string; size?: number }) {
  return (
    <Svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
      {ICON_PATHS[name].map((d) => (
        <Path key={d} d={d} />
      ))}
      {name === 'settings' && (
        <>
          <Circle cx={16} cy={7} r={2.5} />
          <Circle cx={8} cy={17} r={2.5} />
        </>
      )}
    </Svg>
  );
}
