/// <reference types="vitest" />
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: { port: 5742, proxy: { '/api': { target: process.env.VITE_BACKEND ?? 'http://127.0.0.1:8742', changeOrigin: true } } },
  test: { environment: 'jsdom', globals: true, setupFiles: ['./src/setupTests.ts'], css: false },
})
