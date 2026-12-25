import { SegmentedControl } from '@expo/ui/community/segmented-control';
import { useTheme } from '../theme';

/** One of a few values, with the platform's own control. `label` is for the screen reader. */
export function Choice({ label, values, selected, disabled = false, onChange }: {
  label: string;
  values: string[];
  selected: number;
  disabled?: boolean;
  onChange(index: number): void;
}) {
  const theme = useTheme();
  return (
    <SegmentedControl
      accessibilityLabel={label}
      appearance={theme.dark ? 'dark' : 'light'}
      enabled={!disabled}
      values={values}
      selectedIndex={selected}
      onChange={({ nativeEvent }) => onChange(nativeEvent.selectedSegmentIndex)}
    />
  );
}
