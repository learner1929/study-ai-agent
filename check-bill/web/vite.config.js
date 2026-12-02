import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// dev 模式把 /api 代理到 FastAPI(8100); build 产物由 FastAPI 静态托管
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { '/api': 'http://127.0.0.1:8100' },
  },
  build: { outDir: 'dist' },
})
