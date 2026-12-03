import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  // 相对 base：产物用 ./assets/... 引用，配合 index.html 的 <base href>
  // 支持任意子路径挂载（例如 Nginx 反代到 https://host/pcc/）。
  base: './',
  build: { outDir: 'dist', emptyOutDir: true, sourcemap: false },
  server: {
    port: 5173,
    // ws: true 让开发模式下的 /api/pty/*/ws 升级请求也能代理到后端
    proxy: {
      '/api': { target: 'http://127.0.0.1:8788', changeOrigin: true, ws: true },
    },
  },
})
