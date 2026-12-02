/// <reference types="vitest/config" />
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

const BACKEND = process.env.PROSPER_BACKEND ?? 'http://127.0.0.1:8050'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  // Flask serves the production build at /app (see react_app in dashboard.py).
  base: '/app/',
  server: {
    proxy: {
      '/api': {
        target: BACKEND,
        changeOrigin: true,
        // The backend rejects state-changing requests from another origin. In development the page
        // comes from this dev server, so drop the browser's Origin header and act as same-origin.
        configure: (proxy) => {
          proxy.on('proxyReq', (proxyReq) => proxyReq.removeHeader('origin'))
        },
      },
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    css: false,
  },
})
