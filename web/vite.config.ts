import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

/**
 * 首屏拆包（Task 3.1）。
 *
 * 目标：登录页（未登录）只需要 react + router + store + 表单，不要把
 * 仪表盘/内核工作区/终端带进首屏；因此：
 *   1. 业务页面全部走 React.lazy（见 src/App.tsx），Rollup 自动按路由分包；
 *   2. 第三方库按"变化频率"拆成独立 chunk，命中长期缓存（www 里 assets 是
 *      immutable 缓存），升级业务代码时不会让 react/xterm 重新下载。
 * 命名固定成 react-vendor / icons / xterm / qrcode / vendor，便于服务端
 * 只为登录页预加载必要 chunk，也便于回归测试断言（tests/test_appearance.py）。
 */
const CHUNK_BY_PACKAGE: Record<string, string> = {
  react: 'react-vendor',
  'react-dom': 'react-vendor',
  scheduler: 'react-vendor',
  'react-router': 'react-vendor',
  'react-router-dom': 'react-vendor',
  'lucide-react': 'icons',
  qrcode: 'qrcode',
}

function chunkName(id: string): string | undefined {
  if (!id.includes('node_modules')) return undefined
  // pnpm 的真实路径形如 node_modules/.pnpm/react@18.3.1/node_modules/react/index.js
  const m = id.match(/node_modules\/(?:\.pnpm\/[^/]+\/node_modules\/)?(@?[^/]+)/)
  const pkg = m?.[1] ?? ''
  if (pkg === '@xterm') return 'xterm'
  return CHUNK_BY_PACKAGE[pkg]
}

export default defineConfig({
  plugins: [react()],
  // 相对 base：产物用 ./assets/... 引用，配合 index.html 的 <base href>
  // 支持任意子路径挂载（例如 Nginx 反代到 https://host/pcc/）。
  base: './',
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    // 拆包后最大的业务 chunk 也就一百多 KB，超过 600KB 才值得警告
    chunkSizeWarningLimit: 600,
    rollupOptions: {
      output: {
        // 函数形式：任何 node_modules 都会落到一个显式命名的 chunk 里，
        // 不会出现"vendor 全塞进入口"的回退。
        manualChunks: chunkName,
      },
    },
  },
  server: {
    port: 5173,
    // ws: true 让开发模式下的 /api/pty/*/ws 升级请求也能代理到后端
    proxy: {
      '/api': { target: 'http://127.0.0.1:8788', changeOrigin: true, ws: true },
    },
  },
})
