import React, { Suspense } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import Layout from './components/Layout'
import { useStore } from './lib/store'
import { Spinner } from './components/ui'
import Login from './pages/Login'
import ChangePassword from './pages/ChangePassword'
import Dashboard from './pages/Dashboard'
import Cores from './pages/Cores'
import KernelWorkspace from './pages/KernelWorkspace'
import Deploy from './pages/Deploy'
import Subscription from './pages/Subscription'
import Sharing from './pages/Sharing'
import Egress from './pages/Egress'
import Setup from './pages/Setup'
import Operations from './pages/Operations'
import Settings from './pages/Settings'
import Security from './pages/Security'

const NodeConsole = React.lazy(() => import('./pages/NodeConsole'))

export default function App() {
  const { me, loading, role } = useStore()

  if (loading) {
    return (
      <div className="flex h-screen items-center justify-center gap-2.5 text-[13px] text-muted">
        <Spinner /> 正在连接控制中心…
      </div>
    )
  }
  if (!me) return <Login />
  if (me.must_change_password) return <ChangePassword forced />

  const isServer = role === 'server'

  return (
    <Routes>
      <Route element={<Layout />}>
        <Route path="/" element={<Dashboard />} />
        <Route path="/cores" element={<Cores />} />
        <Route path="/cores/:projectId" element={<KernelWorkspace />} />
        <Route path="/setup" element={<Setup />} />
        <Route path="/subscription" element={<Subscription />} />
        <Route path="/operations" element={<Operations />} />
        <Route path="/settings" element={<Settings />} />
        <Route path="/security" element={<Security />} />
        <Route path="/console" element={
          <Suspense fallback={<div className="p-6 text-[13px] text-muted">加载终端组件…</div>}>
            <NodeConsole />
          </Suspense>
        } />

        {/* 角色专属 */}
        {isServer && <Route path="/deploy" element={<Deploy />} />}
        {isServer && <Route path="/sharing" element={<Sharing />} />}
        {!isServer && <Route path="/egress" element={<Egress />} />}

        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  )
}
