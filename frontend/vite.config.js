/// <reference types="vitest" />
import { defineConfig } from 'vite'
import process from 'node:process'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  optimizeDeps: {
    include: ['mapbox-gl', 'react-map-gl'],
    esbuildOptions: {
      target: 'es2020'
    }
  },
  build: {
    target: 'es2020'
  },
  // Tests only: legal.test.ts reads the drafts in ../docs/legal and ../DATA_LICENSE.md to check the
  // copies in src/legal. The dev server keeps Vite's default, which serves nothing above frontend/.
  ...(process.env.VITEST ? { server: { fs: { allow: ['..'] } } } : {}),
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: './src/test/setup.js',
    css: true,
    coverage: {
      provider: 'v8',
      reporter: ['text', 'json', 'html'],
      include: ['src/**/*.{js,jsx,ts,tsx}'],
      exclude: ['src/test/**', 'src/main.jsx'],
    },
  },
})
