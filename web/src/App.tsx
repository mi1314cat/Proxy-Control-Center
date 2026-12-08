import React, { Suspense, lazy } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import { useStore } from './lib/store'
import { Spinner } from './components/ui'
import { BootSkeleton, PageSkeleton } from './components/Loading'
import Login from './pages/Login'
import ChangePassword from './pages/ChangePassword'

/**
 * 首屏拆包（Task 3.1）：登录页与改密页是"未登录时的唯一入口"，保持同步引入；
 * 其余页面（含 Layout 外壳）一律 React.lazy —— 登录页只需要 react + router +
 * store + 表单组件，不把仪表盘/图表/控制台带进首屏。
 */
const Layout = lazy(() => import('./components/Layout'))
const Dashboard = lazy(() => import('./pages/Dashboard'))
const Cores = lazy(() => import('./pages/Cores'))
const KernelWorkspace = lazy(() => import('./pages/KernelWorkspace'))
const Deploy = lazy(() => import('./pages/Deploy'))
const Subscription = lazy(() => import('./pages/Subscription'))
const Sharing = lazy(() => import('./pages/Sharing'))
const Egress = lazy(() => import('./pages/Egress'))
const Setup = lazy(() => import('./pages/Setup'))
const Operations = lazy(() => import('./pages/Operations'))
const Settings = lazy(() => import('./pages/Settings'))
const Security = lazy(() => import('./pages/Security'))
const NodeConsole = lazy(() => import('./pages/NodeConsole'))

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
    <Suspense fallback={<BootSkeleton />}>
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
            <Suspense fallback={<div className="p-6"><PageSkeleton cards={1} /></div>}>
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
    </Suspense>
  )
}
