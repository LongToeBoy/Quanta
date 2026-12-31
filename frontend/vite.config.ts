import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

const backend = process.env.QUANTA_BACKEND ?? 'http://127.0.0.1:8765'

export default defineConfig({
  plugins: [vue()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: { '/api': { target: backend, ws: true, changeOrigin: false } },
  },
})
