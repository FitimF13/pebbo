import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

const core = { target: 'http://127.0.0.1:8100', changeOrigin: false };

export default defineConfig({
  plugins: [react()],
  // During development the PC app talks to a locally running `pebbo serve`. The proxy must
  // pass on the Host of the page: the core only accepts a request whose Origin is its Host.
  // The short form ('/api': 'http://...') would replace the Host with the target's.
  server: { proxy: { '/api': core, '/health': core } },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/network-guard.ts', './src/test/browser.ts'],
  },
});
