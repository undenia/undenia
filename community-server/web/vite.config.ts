// SPDX-License-Identifier: Apache-2.0
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// The built files are embedded in the undenia-server binary and served with
// a strict Content-Security-Policy: no inline scripts or styles, no data:
// fonts. Hence no asset inlining and no module preload polyfill.
export default defineConfig({
  plugins: [react()],
  // @undenia/ui is linked from the repository during development: make sure
  // it shares this application's single copy of React.
  resolve: { dedupe: ['react', 'react-dom', 'react-intl'] },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    assetsInlineLimit: 0,
    modulePreload: { polyfill: false },
    sourcemap: false,
    target: 'es2022',
  },
  server: {
    // `npm run dev` against a server started with tls.mode = "off".
    proxy: { '/v1': 'http://127.0.0.1:8443' },
  },
});
