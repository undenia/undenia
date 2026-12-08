// SPDX-License-Identifier: Apache-2.0
/// <reference types="vitest/config" />
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

export default defineConfig({
  plugins: [react()],
  build: {
    lib: {
      entry: 'src/bundle.ts',
      formats: ['es'],
      fileName: 'index',
      cssFileName: 'styles',
    },
    sourcemap: true,
    target: 'es2022',
    rollupOptions: {
      // Peer and runtime dependencies stay external: the app resolves them once.
      external: [/^react($|\/)/, /^react-dom($|\/)/, /^react-intl($|\/)/],
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./test/setup.ts'],
    css: false,
    coverage: { include: ['src/**'] },
  },
});
