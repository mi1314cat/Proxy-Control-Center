import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import App from './App'
import './index.css'
import { StoreProvider } from './lib/store'
import { ToastProvider } from './components/ui'
import { BASE } from './lib/base'
import ErrorBoundary from './components/ErrorBoundary'
import { installChunkRecovery } from './lib/chunkRecovery'

// 白屏修复（第一层）：挂载 React 之前先装好监听。
// 升级 dist 后旧 hash 资源被删，浏览器缓存里的旧 index.html 会去 import
// 已经不存在的 chunk（Failed to fetch dynamically imported module）。
// 命中后自动刷新一次；已经刷过仍失败则显示"版本已更新"友好页，绝不白屏。
installChunkRecovery()

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {/* 白屏修复（第二层）：任何渲染异常都落到 ErrorBoundary，不再卸载整树变白屏 */}
    <ErrorBoundary>
      {/* basename 跟随子路径挂载，保证 /pcc/ 下深层路由刷新不 404 */}
      <BrowserRouter basename={BASE || undefined}>
        <StoreProvider>
          <ToastProvider>
            <App />
          </ToastProvider>
        </StoreProvider>
      </BrowserRouter>
    </ErrorBoundary>
  </React.StrictMode>,
)
