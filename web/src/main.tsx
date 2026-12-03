import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import App from './App'
import './index.css'
import { StoreProvider } from './lib/store'
import { ToastProvider } from './components/ui'
import { BASE } from './lib/base'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    {/* basename 跟随子路径挂载，保证 /pcc/ 下深层路由刷新不 404 */}
    <BrowserRouter basename={BASE || undefined}>
      <StoreProvider>
        <ToastProvider>
          <App />
        </ToastProvider>
      </StoreProvider>
    </BrowserRouter>
  </React.StrictMode>,
)
