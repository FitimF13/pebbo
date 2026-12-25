/**
 * The app's tabs with the platforms' own tab bar and header: UITabBarController and
 * UINavigationBar on iOS, Material's bottom navigation and toolbar on Android (decision 102).
 * A new area of the app is one more entry in `TABS`. Both platforms show five at most.
 */
import type { ComponentType } from 'react';
import { Platform } from 'react-native';
import { DarkTheme, DefaultTheme, NavigationContainer, type Theme as NavigationTheme } from '@react-navigation/native';
import { createNativeBottomTabNavigator, type NativeBottomTabNavigationOptions } from '@react-navigation/bottom-tabs/unstable';
import { useApprovals } from './approvals';
import { PLATFORM_ICONS } from './components/platformIcons';
import { useStrings } from './i18n';
import type { Strings } from './i18n/de';
import { useNotifications } from './notifications';
import { ApprovalsScreen } from './screens/ApprovalsScreen';
import { ChatScreen } from './screens/ChatScreen';
import { MemoriesScreen } from './screens/MemoriesScreen';
import { RemindersScreen } from './screens/RemindersScreen';
import { SettingsScreen } from './screens/SettingsScreen';
import { useTheme, type Theme } from './theme';

export type TabParams = {
  Chat: undefined;
  Reminders: undefined;
  Approvals: undefined;
  Memories: undefined;
  Settings: undefined;
};

interface TabEntry {
  name: keyof TabParams;
  title: keyof Strings['tabs'];
  icon: keyof typeof PLATFORM_ICONS;
  component: ComponentType;
  /** The chat has Pebbo's face at the top instead of a title. */
  header: boolean;
}

const TABS: TabEntry[] = [
  { name: 'Chat', title: 'chat', icon: 'chat', component: ChatScreen, header: false },
  { name: 'Reminders', title: 'reminders', icon: 'bell', component: RemindersScreen, header: true },
  { name: 'Approvals', title: 'approvals', icon: 'approval', component: ApprovalsScreen, header: true },
  { name: 'Memories', title: 'memories', icon: 'memory', component: MemoriesScreen, header: true },
  { name: 'Settings', title: 'settings', icon: 'settings', component: SettingsScreen, header: true },
];

const Tab = createNativeBottomTabNavigator<TabParams>();

export function Navigation() {
  const theme = useTheme();
  const strings = useStrings();
  const badges: Partial<Record<keyof TabParams, number>> = {
    Reminders: useNotifications().pending.length,
    Approvals: useApprovals().waiting,
  };
  return (
    <NavigationContainer theme={navigationTheme(theme)}>
      <Tab.Navigator screenOptions={screenOptions(theme)}>
        {TABS.map(({ name, title, icon, component, header }) => (
          <Tab.Screen
            key={name}
            name={name}
            component={component}
            options={{
              title: strings.tabs[title],
              headerShown: header,
              tabBarIcon:
                Platform.OS === 'ios'
                  ? { type: 'sfSymbol', name: PLATFORM_ICONS[icon].ios }
                  : { type: 'image', source: PLATFORM_ICONS[icon].android },
              ...(badges[name] ? { tabBarBadge: badges[name] } : {}),
            }}
          />
        ))}
      </Tab.Navigator>
    </NavigationContainer>
  );
}

function screenOptions(theme: Theme): NativeBottomTabNavigationOptions {
  const shared: NativeBottomTabNavigationOptions = {
    tabBarActiveTintColor: theme.accent,
    headerTintColor: theme.text,
    headerShadowVisible: false,
  };
  if (Platform.OS !== 'ios') {
    return {
      ...shared,
      tabBarInactiveTintColor: theme.muted,
      tabBarActiveIndicatorColor: theme.soft,
      // With more than three tabs Material hides the labels of the others. Icons alone are guesswork.
      tabBarLabelVisibilityMode: 'labeled',
      headerStyle: { backgroundColor: theme.background },
    };
  }
  return {
    ...shared,
    headerLargeTitleEnabled: true,
    headerLargeStyle: { backgroundColor: 'transparent' },
    // Content scrolls under the bar. From iOS 26 on, the system adds its own effect at the edge.
    headerTransparent: true,
    ...(Number.parseInt(String(Platform.Version), 10) < 26 ? { headerBlurEffect: 'systemChromeMaterial' } : {}),
  };
}

function navigationTheme(theme: Theme): NavigationTheme {
  const base = theme.dark ? DarkTheme : DefaultTheme;
  return {
    ...base,
    colors: {
      ...base.colors,
      primary: theme.accent,
      background: theme.background,
      card: theme.card,
      text: theme.text,
      border: theme.cardBorder,
      notification: theme.glowStrong,
    },
  };
}
