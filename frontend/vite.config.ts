/// <reference types="vitest/config" />
import react from '@vitejs/plugin-react'
import { defineConfig, type ProxyOptions } from 'vite'

const BACKEND = process.env.PROSPER_BACKEND ?? 'http://127.0.0.1:8050'
// The backend rejects state-changing requests from another origin. In development the page
// comes from this dev server, so drop the browser's Origin header and act as same-origin.
const backend: ProxyOptions = {
  target: BACKEND,
  changeOrigin: true,
  configure: (proxy) => {
    proxy.on('proxyReq', (proxyReq) => proxyReq.removeHeader('origin'))
  },
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  // Flask serves the production build at /app (see react_app in dashboard.py).
  base: '/app/',
  server: {
    proxy: {
      '/api': backend,
      // Sign in through the dev server so its own origin gets the session cookie:
      // http://localhost:5173/login?next=/app/
      '^/(login|logout|account|forgot|reset)(\\?.*)?$': backend,
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    css: false,
  },
})
