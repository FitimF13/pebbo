import { defineConfig } from 'vitest/config';

export default defineConfig({
  resolve: {
    // The screens run on react-native-web in tests. It is only a test tool, there is no web version of the app.
    alias: {
      'react-native': 'react-native-web',
      '@react-native/assets-registry/registry': 'react-native-web/dist/modules/AssetRegistry',
    },
    mainFields: ['module', 'main'],
    extensions: ['.web.tsx', '.web.ts', '.web.js', '.mjs', '.js', '.ts', '.tsx', '.json'],
  },
  define: { __DEV__: 'false' },
  test: {
    environment: 'node',
    include: ['src/**/*.test.{ts,tsx}'],
    // The same guard as the web app: tests may only reach loopback (docs/development.md).
    setupFiles: ['../web/src/test/network-guard.ts'],
    // Buttons really rest for 0.7 s, so one test takes almost 5 s, the default limit. This one only stops a test that hangs.
    testTimeout: 20_000,
    // Packages for React Native have to go through the settings above.
    server: { deps: { inline: [/react-native/, /@react-navigation/, /@expo\/ui/] } },
  },
});
