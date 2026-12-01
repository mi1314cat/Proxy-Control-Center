import React, { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import './src/index.css'
import { ToastProvider } from './src/components/ui'
import { api, setCsrf } from './src/lib/api'
import NodeConsole from './src/pages/NodeConsole'

function Boot() {
  const [state, setState] = useState('登录中…')
  useEffect(() => {
    void (async () => {
      try {
        const r = await api.post<{ csrf: string }>('/api/auth/login', {
          username: 'admin', password: 'Verify-2026!x',
        })
        setCsrf(r.csrf)
        setState('ready')
      } catch (e) {
        setState(`登录失败: ${e instanceof Error ? e.message : String(e)}`)
      }
    })()
  }, [])
  if (state !== 'ready') return <div className="p-6 text-sm">{state}</div>
  return (
    <ToastProvider>
      <div className="min-h-screen bg-bg p-4 text-ink">
        <NodeConsole />
      </div>
    </ToastProvider>
  )
}

createRoot(document.getElementById('root')!).render(<Boot />)
