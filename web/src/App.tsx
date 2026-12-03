import React, { Suspense } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import Layout from './components/Layout'
import { useStore } from './lib/store'
import { Spinner } from './components/ui'
import Login from './pages/Login'
import ChangePassword from './pages/ChangePassword'
import Dashboard from './pages/Dashboard'
import Hosts from './pages/Hosts'
import HostDetail from './pages/HostDetail'
import Cores from './pages/Cores'
import CoreDetail from './pages/CoreDetail'
import Nodes from './pages/Nodes'
import Sharing from './pages/Sharing'
import Studio from './pages/Studio'
import Create from './pages/Create'
import Operations from './pages/Operations'
import Security from './pages/Security'
import Settings from './pages/Settings'
import Pull from './pages/Pull'
import Subscription from './pages/Subscription'
import Deploy from './pages/Deploy'
import Egress from './pages/Egress'
import Clients from './pages/Clients'
import LanDistribution from './pages/LanDistribution'
const NodeConsole = React.lazy(() => import('./pages/NodeConsole'))

export default function App() {
  const { me, loading, role } = useStore()

  if (loading) {
    return (
      <div className="flex h-screen items-center justify-center gap-3 text-sm text-muted">
        <Spinner /> 正在连接控制中心…
      </div>
    )
  }
  if (!me) return <Login />

  // 首次登录强制改密：在进入应用前拦截，避免用户面对一个处处 403 的界面
  if (me.must_change_password) return <ChangePassword forced />

  const isServer = role === 'server'

  return (
    <Routes>
      <Route element={<Layout />}>
        <Route path="/" element={<Dashboard />} />
        <Route path="/cores" element={<Cores />} />
        <Route path="/cores/:projectId" element={<CoreDetail />} />
        <Route path="/nodes" element={<Nodes />} />
        <Route path="/operations" element={<Operations />} />
        <Route path="/console" element={
          <Suspense fallback={<div className="p-6 text-sm text-muted">加载终端组件…</div>}>
            <NodeConsole />
          </Suspense>
        } />
        <Route path="/security" element={<Security />} />
        <Route path="/settings" element={<Settings />} />

        {/* 服务端专属 */}
        {isServer && <Route path="/sharing" element={<Sharing />} />}
        <Route path="/subscription" element={<Subscription />} />
        {isServer && <Route path="/deploy" element={<Deploy />} />}

        {/* 客户端专属 */}
        {!isServer && <Route path="/clients" element={<Clients />} />}
        {!isServer && <Route path="/lan" element={<LanDistribution />} />}
        {!isServer && <Route path="/egress" element={<Egress />} />}

        {/* 过渡期保留（P2 内核工作区、P3 订阅页会替换它们） */}
        <Route path="/hosts" element={<Hosts />} />
        <Route path="/hosts/:id" element={<HostDetail />} />
        <Route path="/pull" element={<Pull />} />
        <Route path="/studio" element={<Studio />} />
        <Route path="/create" element={<Create />} />

        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  )
}
